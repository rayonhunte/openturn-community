"""Email through any mail server, with Python's standard library. Selected only by explicit configuration.

    python -m backend.smtp test <address>   # one test email, so the owner can check the settings

TLS with a verified certificate is required, except to a server on a private network address, and then no
password is ever sent. No exception, log line or failure category carries an address, a message body, the
server's text or the password. Plain SMTP has no delivery reports, so a message stops at "sent".
"""
from __future__ import annotations

import ipaddress
import os
import re
import smtplib
import socket
import ssl
import sys
import time
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from urllib.parse import urlsplit
from uuid import uuid4

from . import email_message
from .email_message import ADDRESS, Email
from .providers import Accepted, InvalidCallback, Message, PermanentFailure, TemporaryFailure

# The longest line SMTP allows. Shorter ones make Python fold a long stop link into an encoded form that mail apps
# do not recognise in List-Unsubscribe.
POLICY = SMTP.clone(max_line_length=998)
TIMEOUT = 8.0  # Seconds for each step of the conversation.
BUDGET = 20.0  # No new step starts after this, so a slow server cannot outlast the worker's claim on a message.
# A refusal can also mean the server will not send for us at all, which is no fault of the address.
POLICY_REFUSAL = re.compile(rb"(?<![0-9.])5\.7\.[0-9]|relay", re.I)
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
SECURITY = ("starttls", "tls", "none")


def private_addresses(host: str, port: int) -> list[str]:
    """The addresses of a server on this machine or a private network. Refuses a name that also leads elsewhere."""
    found = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not found or not all(address.is_private for address in found):
        raise TemporaryFailure("provider_config")
    return list(dict.fromkeys(map(str, found)))


class _Bounded:
    """An smtplib connection with one time budget for the whole conversation."""

    def __init__(self, *args, **options):
        self._until = time.monotonic()+BUDGET
        super().__init__(*args, **options)

    def putcmd(self, *args):
        if time.monotonic() > self._until:
            self.close()
            raise smtplib.SMTPServerDisconnected("Too slow")
        super().putcmd(*args)


class _Plain(_Bounded, smtplib.SMTP):
    pass


class _Private(_Plain):
    """Connects to the very addresses that were checked, not to the name again. A name can lead to several, such
    as IPv6 and IPv4, while the server answers on only one, so each is tried within the time one would get."""

    def __init__(self, addresses, *args, **options):
        self._addresses = addresses
        super().__init__(addresses[0], *args, **options)

    def _get_socket(self, _host, port, timeout):
        for address in self._addresses:
            try:
                connected = socket.create_connection((address, port), timeout/len(self._addresses))
            except OSError as error:
                failure = error
            else:
                connected.settimeout(timeout)
                return connected
        raise failure


class _Encrypted(_Bounded, smtplib.SMTP_SSL):
    pass


class SmtpAdapter:
    name = "smtp"

    def __init__(self, host: str, port: int, security: str, sender: str, *, stop_key: bytes, origin: str,
                 username: str = "", password: str = "", allowlist: frozenset[str] | None = None,
                 ca: str | None = None):
        if security not in SECURITY or not HOST.fullmatch(host) or not 1 <= port <= 65535:
            raise ValueError("Unsafe mail server, port or security setting.")
        if bool(username) != bool(password) or security == "none" and password:
            raise ValueError("A mail password needs a user name and an encrypted connection.")
        self.host, self.port, self.security, self.sender = host, port, security, sender
        self.allowlist = allowlist
        self._stop_key, self.origin = stop_key, origin
        self._username, self._password = username, password
        self._context = None if security == "none" else ssl.create_default_context(cafile=ca)

    def __repr__(self):
        return "SmtpAdapter()"

    def close(self):
        pass  # Each message uses its own short connection.

    def refuses(self, destination: str) -> str | None:
        if not destination.isascii():
            return "rejected"  # Needs a mail extension many servers lack.
        return email_message.refuses(destination, self.allowlist)

    def send(self, message: Message) -> Accepted:
        refused = self.refuses(message.destination)
        if refused:
            raise PermanentFailure(refused)
        # The same ID on a retry lets mail systems recognise a repeat.
        return self.deliver(message.destination, email_message.compose(message, self._stop_key, self.origin),
                            message.message_id)

    def deliver(self, destination: str, email: Email, message_id: str) -> Accepted:
        mail = EmailMessage(policy=POLICY)
        mail["From"] = Address(email.sender, addr_spec=self.sender)
        mail["To"] = destination
        mail["Subject"] = email.subject
        mail["Date"] = formatdate()
        mail["Message-ID"] = f"<{message_id}@{self.sender.partition('@')[2]}>"
        mail["Auto-Submitted"] = "auto-generated"
        for key, value in email.headers.items():
            mail[key] = value
        mail.set_content(email.text)
        connection = None
        try:
            connection = self._connect()
            connection.sendmail(self.sender, [destination], mail.as_bytes())
        except smtplib.SMTPRecipientsRefused as error:
            raise self._failure(*next(iter(error.recipients.values()), (0, b""))) from None
        except smtplib.SMTPDataError as error:
            raise self._failure(error.smtp_code, error.smtp_error) from None
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPSenderRefused, smtplib.SMTPNotSupportedError,
                ssl.SSLError):
            # The settings are at fault, not the customer: retry, then expire, and let status show it.
            raise TemporaryFailure("provider_config") from None
        except (smtplib.SMTPException, OSError):
            raise TemporaryFailure("provider_unavailable") from None  # The original can name the address.
        else:
            # Accepted. Trouble while saying goodbye must not make the worker send it again.
            try:
                connection.quit()
            except (smtplib.SMTPException, OSError):
                pass
            return Accepted(message_id)
        finally:
            if connection:
                connection.close()

    def _connect(self):
        name = urlsplit(self.origin).hostname  # Say who we are without looking up this container's name.
        if self.security == "tls":
            connection = _Encrypted(self.host, self.port, name, timeout=TIMEOUT, context=self._context)
        elif self.security == "starttls":
            connection = _Plain(self.host, self.port, name, timeout=TIMEOUT)
        else:
            connection = _Private(private_addresses(self.host, self.port), self.port, name, timeout=TIMEOUT)
        try:
            if self.security == "starttls":
                connection.starttls(context=self._context)
            if self._username:
                connection.login(self._username, self._password)
        except BaseException:
            connection.close()
            raise
        return connection

    @staticmethod
    def _failure(code: int, reply: bytes) -> Exception:
        if code >= 500 and POLICY_REFUSAL.search(reply):
            return TemporaryFailure("provider_config")
        return PermanentFailure("rejected") if 500 <= code < 600 else TemporaryFailure("rate_limited")

    def parse_callback(self, headers: dict, body: bytes):
        raise InvalidCallback  # Plain SMTP sends no reports.


def from_environment() -> SmtpAdapter:
    """Raises ValueError, never echoing a value, when a setting is missing or unsafe."""
    common = email_message.settings()
    try:
        port = int(os.environ.get("OPENTURN_SMTP_PORT") or 587)
        return SmtpAdapter(os.environ.get("OPENTURN_SMTP_HOST", ""), port,
                           os.environ.get("OPENTURN_SMTP_SECURITY") or "starttls", common.pop("sender"),
                           username=os.environ.get("OPENTURN_SMTP_USERNAME", ""),
                           password=os.environ.get("OPENTURN_SMTP_PASSWORD", ""),
                           ca=os.environ.get("OPENTURN_SMTP_CA") or None, **common)
    except (ValueError, OSError):
        raise ValueError("Check OPENTURN_SMTP_HOST, _PORT, _SECURITY (starttls, tls or none), _USERNAME and "
                         "_PASSWORD. A password needs a user name and an encrypted connection.") from None


ADVICE = {
    "provider_config": "The mail server refused the settings. Check the host, port, security, user name, password "
                       "and sender address, and that its certificate is valid for that host name.",
    "provider_unavailable": "The mail server could not be reached. Check the host and port, and that this machine "
                            "may make outgoing connections on that port.",
    "rate_limited": "The mail server asked to try later.",
    "rejected": "The mail server refused this address or message.",
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "test" or not ADDRESS.fullmatch(argv[1].strip().lower()):
        print("Give one address: test you@example.com", file=sys.stderr)
        return 2
    try:
        adapter = from_environment()
        adapter.deliver(argv[1].strip().lower(), Email("OpenTurn", "OpenTurn: test email",
                        "Email from your OpenTurn install works.\n", {}), str(uuid4()))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (TemporaryFailure, PermanentFailure) as error:
        print(ADVICE.get(error.category, "The test email could not be sent."), file=sys.stderr)
        return 1
    print("The mail server accepted the test email. Check that it arrived, and is not marked as spam.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
