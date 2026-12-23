"""The words the server sends to people: refusals, ticket updates, emails, consent notices and its own pages.

They live in the catalogue (``text_en.py``) and are read with ``say`` when they are needed, never when a module
loads, so a language chosen at startup applies everywhere. Operator output (startup errors, command-line tools
and logs) is not here and stays English.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .text_en import EN

PART = re.compile(r"\{([a-z_]+)\}")
BRACES = re.compile(r"\{([^{}]*)\}")  # Anything a translator wrote as a part.
# A language, then at most a script (Hans), a country (BR) or a region number (419): what a browser accepts,
# and short enough for a consent notice's stored version.
CODE = r"[a-z]{2,3}(-([A-Z][a-z]{3}|[A-Z]{2}|[0-9]{3}))?"
ENGLISH = "en"
SETTING = "OPENTURN_LANGUAGE"
LANGUAGES = Path(__file__).resolve().parent.parent / "languages"
INDEX = Path(__file__).resolve().parent.parent / "web" / "index.html"
_active: dict = {"code": ENGLISH, "table": {}, "pages": {}}


def parts(wording: str) -> set[str]:
    return set(PART.findall(wording))


def fits(wording: str, english: str) -> bool:
    """A translation carries exactly the parts its English entry has, and no brace besides. One left out,
    misspelt or left open would reach a customer unfilled: an email without its stop link, for one."""
    return set(BRACES.findall(wording)) == parts(english) and not set("{}") & set(BRACES.sub("", wording))


def say(key: str, /, **values) -> str:
    """The wording for ``key`` in the install's language, with each ``{part}`` filled once.
    A part's value is never read again for parts of its own, so a customer's text cannot ask for one."""
    wording = _active["table"].get(key) or EN[key]
    return PART.sub(lambda part: str(values[part.group(1)]), wording)


def language() -> str:
    return _active["code"]


def edition(key: str) -> str:
    """Names the translated wording of ``key``, or nothing while it reads in English. A record of what
    someone agreed to adds this to the notice's version, so it never points at wording they did not see."""
    wording = _active["table"].get(key)
    return f'.{_active["code"]}.{hashlib.sha256(wording.encode()).hexdigest()[:6]}' if wording else ""


def known(key: str) -> set[str]:
    """Every wording of ``key`` this install may have used: English, the language in use and each language
    that ships. Stored text written before a change of language is recognised by these."""
    found = {EN[key], _active["table"].get(key) or EN[key]}
    for path in LANGUAGES.glob("*.json"):
        try:
            found.add(json.loads(path.read_text(encoding="utf-8"))["server"][key])
        except (OSError, ValueError, KeyError, TypeError):
            continue  # A file that is not in use and cannot be read is nobody's wording.
    return {wording for wording in found if isinstance(wording, str) and wording}


def pages() -> dict[str, str]:
    """The translation of the pages' own wording, which the server hands over and the pages check."""
    return _active["pages"]


def shell() -> str:
    """The page every screen starts from, naming the install's language. A page reads the language from here
    and asks for its translation before it draws anything."""
    return INDEX.read_text(encoding="utf-8").replace('<html lang="en">', f'<html lang="{language()}">', 1)


def set_language(code: str = ENGLISH, table: dict[str, str] | None = None,
                 pages: dict[str, str] | None = None) -> None:
    """Use a translation. Whatever it leaves out stays English. It is refused whole if it names an entry the
    catalogue lacks or its parts differ from the English entry's, so a faulty table fails at startup and not
    in front of a customer."""
    table, pages = dict(table or {}), dict(pages or {})
    if not re.fullmatch(CODE, code):
        raise ValueError("The language code is not valid.")
    for key, wording in table.items():
        if key not in EN or not isinstance(wording, str) or not fits(wording, EN[key]):
            raise ValueError(f"The translation does not fit the catalogue: {key}")
    if not all(isinstance(key, str) and isinstance(wording, str) for key, wording in pages.items()):
        raise ValueError("The translation of the pages must be wording by name.")
    _active.update(code=code, table=table, pages=pages)


def read(code: str, folder: Path = LANGUAGES) -> tuple[dict, dict]:
    """The two halves of ``languages/<code>.json``: what the server says and what the pages show."""
    if not re.fullmatch(CODE, code):  # Before the code names a file.
        raise ValueError(f"{SETTING} must be a language code such as es or pt-BR.")
    try:
        found = json.loads((folder / f"{code}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{SETTING} is {code}, and there is no languages/{code}.json.") from None
    except (OSError, ValueError):
        raise ValueError(f"languages/{code}.json could not be read as JSON.") from None
    if (not isinstance(found, dict) or set(found) - {"server", "pages"}
            or not all(isinstance(half, dict) for half in found.values())):
        raise ValueError(f'languages/{code}.json must hold "server" and "pages", each wording by name.')
    return found.get("server", {}), found.get("pages", {})


def install_language(environ=os.environ, folder: Path = LANGUAGES) -> None:
    """Use the language the install names. English is built in and needs no file."""
    code = (environ.get(SETTING) or "").strip() or ENGLISH
    if code == ENGLISH:
        return set_language()
    try:
        set_language(code, *read(code, folder))
    except ValueError as error:
        raise ValueError(f"{error} ({SETTING}={code})" if SETTING not in str(error) else str(error)) from None


# Every program that says anything loads this module, so each one speaks the install's language, and a
# faulty translation stops it as it starts.
install_language()
