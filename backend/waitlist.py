"""Hosted-service waitlist for the public landing page: the one place visitors leave real details.

Sign-ups live in their own SQLite file, apart from the fictional demo data, so demo expiry and
resets never touch them. They arrive as a plain, script-free form post handled by the HTTP
boundary. Operators read and prune the list from the command line:

    python -m backend.waitlist export            CSV of every sign-up on stdout
    python -m backend.waitlist remove <email>    delete one address (a removal request)

The file is OPENTURN_WAITLIST_DB, or waitlist.sqlite next to OPENTURN_DB.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import threading
from collections import deque
from contextlib import contextmanager
from html import escape
from pathlib import Path
from time import monotonic

from sqlalchemy import BigInteger, Column, MetaData, String, Table, create_engine, delete, func, insert, select, update

from .domain import RuleError, timestamp, uid
from .text import say

PATH = "/waitlist"
ANCHOR = "/welcome#waitlist"
INTERESTS = {"hosted-monthly": "Hosted, monthly", "hosted-yearly": "Hosted, yearly", "setup": "Setup & support"}
FIELDS = {"email", "business", "interest", "consent", "website"}
BODY_LIMIT = 2048
MAX_ROWS = 5000
PER_PEER, OVERALL, WINDOW_SECONDS = 5, 100, 3600
EMAIL_MAX, BUSINESS_MAX = 254, 80
# Deliberately simple: one @, a dotted domain, no spaces or control characters.
EMAIL = re.compile(r"[^\s@<>\"\x00-\x1f\x7f]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
CONTACT = "help@hunteinvest.com"


class Invalid(ValueError):
    """A visitor's input problem, shown back on the form."""


START, END = "<!-- waitlist:start -->\n", "<!-- waitlist:end -->\n"
MAILTO = f'mailto:{CONTACT}?subject=OpenTurn%20hosted%20waitlist'


def landing_html(html: str, *, offered: bool) -> str:
    """The welcome page with its waitlist form, or, where no waitlist is kept, with the form
    removed and the join buttons back on the email link. The markers never reach the browser."""
    start, end = html.index(START), html.index(END)
    if offered:
        return html[:start] + html[start + len(START):end] + html[end + len(END):]
    return (html[:start] + html[end + len(END):]).replace('href="#waitlist"', f'href="{MAILTO}"')


def default_path() -> Path:
    explicit = os.environ.get("OPENTURN_WAITLIST_DB")
    if explicit:
        return Path(explicit)
    root = Path(__file__).resolve().parents[1]
    return Path(os.environ.get("OPENTURN_DB", str(root / "data" / "openturn.sqlite"))).parent / "waitlist.sqlite"


def clean(fields: dict[str, str]) -> tuple[str, str, str]:
    """Validate a submission. Returns (email, business, interest) or raises Invalid."""
    email = fields.get("email", "").strip().lower()
    business = " ".join(fields.get("business", "").split())
    interest = fields.get("interest", "")
    if not email or len(email) > EMAIL_MAX or not EMAIL.fullmatch(email):
        raise Invalid("Enter a valid email address.")
    if len(business) > BUSINESS_MAX or any(ord(c) < 32 or ord(c) == 127 for c in business):
        raise Invalid(f"Keep the business name under {BUSINESS_MAX} characters.")
    if interest not in INTERESTS:
        raise Invalid("Choose what you are interested in.")
    if fields.get("consent") != "yes":
        raise Invalid("Tick the box so we may email you about the hosted service.")
    return email, business, interest


class WaitlistStore:
    """One SQLite file. BEGIN IMMEDIATE serializes every write."""

    def __init__(self, path: Path | str, *, max_rows: int | None = None):
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"timeout": 10, "check_same_thread": False})
        metadata = MetaData()
        self.table = Table(
            "waitlist", metadata,
            Column("id", String(36), primary_key=True),
            Column("email", String(EMAIL_MAX), nullable=False, unique=True),
            Column("business", String(BUSINESS_MAX), nullable=False),
            Column("interest", String(20), nullable=False),
            Column("created_at", BigInteger, nullable=False),
            Column("consented_at", BigInteger, nullable=False),
        )
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.commit()
        metadata.create_all(self.engine)  # Only this project's local file; never a remote migration.
        self.max_rows = MAX_ROWS if max_rows is None else max_rows

    @contextmanager
    def atomic(self):
        with self.engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def join(self, email: str, business: str, interest: str) -> None:
        """Add or refresh a sign-up. A repeat address updates its row, so the outcome never reveals
        whether it was already listed. Raises RuleError(503) when the list is full."""
        now = timestamp()
        with self.atomic() as c:
            existing = c.execute(select(self.table.c.id).where(self.table.c.email == email)).scalar_one_or_none()
            if existing:
                c.execute(update(self.table).where(self.table.c.id == existing)
                          .values(business=business, interest=interest, consented_at=now))
                return
            if c.execute(select(func.count()).select_from(self.table)).scalar_one() >= self.max_rows:
                raise RuleError(say("limit.waitlist.closed"), 503)
            c.execute(insert(self.table).values(id=uid(), email=email, business=business, interest=interest,
                                                created_at=now, consented_at=now))

    def rows(self) -> list[dict]:
        with self.engine.connect() as c:
            result = c.execute(select(self.table.c.email, self.table.c.business, self.table.c.interest,
                                      self.table.c.created_at, self.table.c.consented_at)
                               .order_by(self.table.c.created_at, self.table.c.email))
            return [dict(row._mapping) for row in result]

    def remove(self, email: str) -> bool:
        with self.atomic() as c:
            return c.execute(delete(self.table).where(self.table.c.email == email.strip().lower())).rowcount > 0

    def close(self) -> None:
        self.engine.dispose()


class Limiter:
    """Sign-ups per visitor address and overall in a sliding window. In-memory, one worker.
    A slot is reserved before the body is read, so parallel posts cannot outrun it."""

    def __init__(self, per_peer: int = PER_PEER, overall: int = OVERALL, window: float = WINDOW_SECONDS):
        self.per_peer, self.overall, self.window = per_peer, overall, window
        self._peers: dict[str, deque] = {}
        self._all: deque = deque()
        self._lock = threading.Lock()

    def admit(self, peer: str) -> int:
        """Reserve one sign-up. Returns 0 when admitted, otherwise seconds to wait."""
        now = monotonic()
        with self._lock:
            for window in (self._all, *self._peers.values()):
                while window and window[0] <= now - self.window:
                    window.popleft()
            for key in [k for k, v in self._peers.items() if not v]:
                del self._peers[key]
            own = self._peers.get(peer, ())
            blocked = own if len(own) >= self.per_peer else self._all if len(self._all) >= self.overall else None
            if blocked:
                return max(1, int(blocked[0] + self.window - now) + 1)
            self._peers.setdefault(peer, deque()).append(now)
            self._all.append(now)
            return 0


def page(*, message: str = "", values: dict[str, str] | None = None, done: bool = False) -> str:
    """The thank-you page, or the form again with an error. Script-free; every value is escaped."""
    values = values or {}
    style = (
        "body{font-family:Inter,Segoe UI,Arial,sans-serif;background:#f6f7f4;color:#1f3530;margin:0;"
        "min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px}"
        "main{background:#fff;border:1px solid #e2e7dc;border-radius:12px;padding:32px;max-width:440px;width:100%}"
        "h1{font-size:22px;margin:0 0 8px}p{font-size:15px;line-height:1.6;color:#4c5d50;margin:0 0 16px}"
        "label{display:block;font-size:14px;font-weight:600;margin:0 0 6px}"
        "input[type=email],input[type=text]{width:100%;box-sizing:border-box;font-size:16px;padding:11px;"
        "border:1px solid #6b7c6b;border-radius:6px;margin-bottom:14px}"
        "fieldset{border:0;padding:0;margin:0 0 14px}legend{font-size:14px;font-weight:600;margin-bottom:6px}"
        ".choice{display:flex;gap:8px;align-items:center;font-weight:500;margin:4px 0}"
        "button{margin-top:8px;width:100%;min-height:44px;font-size:15px;font-weight:600;color:#fff;"
        "background:#174d40;border:0;border-radius:6px;cursor:pointer}"
        "input:focus-visible,button:focus-visible,a:focus-visible{outline:3px solid #c9a35a;outline-offset:3px}"
        ".e{color:#87402b;font-weight:600}.hp{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}"
        "a{color:#174d40;font-weight:600}"
    )
    head = ('<!doctype html><html lang="en"><head><meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
            f"<title>OpenTurn · hosted waitlist</title><style>{style}</style></head><body><main>")
    tail = "</main></body></html>"
    if done:
        return (head + "<h1>You're on the list</h1>"
                "<p>Thanks for your interest in hosted OpenTurn. We'll email you when it's ready. "
                f'To be removed at any time, write to <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>'
                '<p><a href="/welcome">Back to OpenTurn</a> · <a href="/privacy">Privacy notice</a></p>' + tail)
    note = f'<p role="alert" class="e">{escape(message)}</p>' if message else ""
    chosen = values.get("interest", "hosted-monthly")
    choices = "".join(
        f'<label class="choice"><input type="radio" name="interest" value="{key}"'
        f'{" checked" if key == chosen else ""}> {escape(label)}</label>' for key, label in INTERESTS.items())
    return (head + "<h1>Join the hosted waitlist</h1>" + note
            + f'<form method="post" action="{PATH}">'
            '<label for="email">Email</label>'
            f'<input id="email" name="email" type="email" autocomplete="email" required maxlength="{EMAIL_MAX}"'
            f' value="{escape(values.get("email", ""))}">'
            '<label for="business">Business name (optional)</label>'
            f'<input id="business" name="business" type="text" autocomplete="organization" maxlength="{BUSINESS_MAX}"'
            f' value="{escape(values.get("business", ""))}">'
            f"<fieldset><legend>I'm interested in</legend>{choices}</fieldset>"
            '<label class="choice"><input type="checkbox" name="consent" value="yes" required> '
            "Email me about OpenTurn's hosted service. I can ask to be removed at any time.</label>"
            '<div class="hp" aria-hidden="true"><label for="website">Leave this empty</label>'
            '<input id="website" name="website" type="text" tabindex="-1" autocomplete="off"></div>'
            "<button>Join the waitlist</button></form>"
            '<p><a href="/welcome">Back to OpenTurn</a> · <a href="/privacy">Privacy notice</a></p>' + tail)


def cell(value: str) -> str:
    """Keep visitor text inert when the export is opened in a spreadsheet."""
    return "'" + value if value[:1] in {"=", "+", "-", "@", "\t", "\r"} else value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["export", "remove"])
    parser.add_argument("email", nargs="?")
    args = parser.parse_args(argv)
    if (args.action == "remove") != bool(args.email):
        parser.error("remove takes one email address; export takes none.")
    store = WaitlistStore(default_path())
    try:
        if args.action == "export":
            writer = csv.writer(sys.stdout)
            writer.writerow(["email", "business", "interest", "created_at", "consented_at"])
            for row in store.rows():
                writer.writerow([cell(row["email"]), cell(row["business"]), row["interest"],
                                 row["created_at"], row["consented_at"]])
            return 0
        removed = store.remove(args.email)
        print("Removed." if removed else "No such address.")
        return 0 if removed else 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
