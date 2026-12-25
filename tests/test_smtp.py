"""The SMTP adapter against a small scripted mail server on loopback. Nothing leaves the machine."""
import base64
import datetime
import email
import email.policy
import inspect
import ipaddress
import socket
import ssl
import threading
import time
from uuid import uuid4

import pytest

from backend import email_message, notify, smtp
from backend.providers import Accepted, Message, PermanentFailure, TemporaryFailure
from backend.smtp import SmtpAdapter

ORIGIN, SENDER, TO = 'https://queue.example.test', 'queue@example.test', 'riley@example.test'
STOP = b's'*40


@pytest.fixture(scope='session')
def certificate(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'mail.example.test')])
    built = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
             .serial_number(1).not_valid_before(now-datetime.timedelta(days=1))
             .not_valid_after(now+datetime.timedelta(days=1))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), False)
             .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    path = tmp_path_factory.mktemp('mail')/'mail.pem'
    path.write_bytes(built.public_bytes(serialization.Encoding.PEM)+key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(path)


class Server:
    """Answers one command at a time; `replies` overrides the answer to a command, None hangs up."""

    def __init__(self, certificate, *, starttls=True, tls=False, replies=None, delay=0):
        self.replies, self.mails, self.raw, self.commands = replies or {}, [], [], []
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate)
        self.starttls, self.tls, self.delay = starttls, tls, delay
        self.socket = socket.create_server(('127.0.0.1', 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            try:
                self.talk(connection)
            except (OSError, ssl.SSLError):
                pass
            finally:
                connection.close()

    def talk(self, connection):
        secure = self.tls
        if secure:
            connection = self.context.wrap_socket(connection, server_side=True)
        lines = connection.makefile('rb')
        connection.sendall(b'220 test\r\n')
        while line := lines.readline():
            command = line.decode().strip()
            verb = command.split(' ')[0].split(':')[0].upper()
            self.commands.append((verb, secure, command))
            time.sleep(self.delay)
            answer = self.replies.get(verb, '235 ok' if verb == 'AUTH' else '250 ok')
            if answer is None:
                return
            if verb == 'EHLO':
                answer = '250-test\r\n'+('250-STARTTLS\r\n' if self.starttls and not secure else '')+'250 AUTH PLAIN'
            elif verb == 'STARTTLS':
                connection.sendall(b'220 go\r\n')
                connection = self.context.wrap_socket(connection, server_side=True)
                lines, secure = connection.makefile('rb'), True
                continue
            elif verb == 'DATA':
                connection.sendall(b'354 go\r\n')
                body = b''
                while not body.endswith(b'\r\n.\r\n'):
                    body += lines.readline()
                answer = self.replies.get('BODY', '250 stored')
                if answer.startswith('250'):
                    self.raw.append(body)
                    self.mails.append(email.message_from_bytes(body[:-5], policy=email.policy.default))
            connection.sendall(answer.encode()+b'\r\n')


@pytest.fixture
def mail(certificate):
    servers = []

    def start(security='starttls', *, adapter=None, **options):
        server = Server(certificate, tls=security == 'tls', **options)
        servers.append(server)
        settings = {'stop_key': STOP, 'origin': ORIGIN, 'ca': certificate, **(adapter or {})}
        return server, SmtpAdapter('localhost', server.port, security, SENDER, **settings)
    yield start
    for server in servers:
        server.socket.close()


def message(**changes):
    values = {'message_id': str(uuid4()), 'channel': 'email', 'kind': 'called', 'destination': TO,
              'business': 'Café Zürich', 'body': 'Ticket A01: please go to Desk 1.', 'tenant_id': str(uuid4()),
              'workspace_id': str(uuid4()), 'ticket_id': str(uuid4())}
    return Message(**{**values, **changes})


@pytest.mark.parametrize('security', ['starttls', 'tls'])
def test_a_message_arrives_complete_over_verified_tls(mail, security):
    server, adapter = mail(security, adapter={'username': 'queue', 'password': 'secret-phrase'})
    sent = message()
    assert adapter.send(sent) == Accepted(sent.message_id)
    [arrived] = server.mails
    assert arrived['From'] == 'Café Zürich via OpenTurn <queue@example.test>' and arrived['To'] == TO
    assert arrived['Subject'] == 'Café Zürich: it is your turn'
    assert arrived['Message-ID'] == f'<{sent.message_id}@example.test>' and arrived['Date']
    text = arrived.get_content()
    link = arrived['List-Unsubscribe'].strip('<>')
    assert sent.body in text and link in text and link.startswith(ORIGIN+'/stop/')
    assert arrived['List-Unsubscribe-Post'] == 'List-Unsubscribe=One-Click'
    # Mail apps read this header as it stands, so it must be one plain line however long the link is.
    assert f'\r\nList-Unsubscribe: <{link}>\r\n'.encode() in server.raw[0]
    # The password, addresses and text only ever travel encrypted.
    assert all(secure for verb, secure, _ in server.commands if verb in {'AUTH', 'MAIL', 'RCPT', 'DATA'})
    login = next(command for verb, _, command in server.commands if verb == 'AUTH')
    assert base64.b64decode(login.split()[-1]) == b'\0queue\0secret-phrase'


def test_no_password_or_message_is_sent_without_encryption(mail):
    server, adapter = mail(starttls=False, adapter={'username': 'queue', 'password': 'secret-phrase'})
    with pytest.raises(TemporaryFailure, match='provider_config'):
        adapter.send(message())
    assert {verb for verb, _, _ in server.commands} <= {'EHLO', 'QUIT'}


@pytest.mark.parametrize('security', ['starttls', 'tls'])
def test_an_unverifiable_certificate_is_refused(mail, security):
    server, adapter = mail(security, adapter={'ca': None})
    with pytest.raises(TemporaryFailure, match='provider_config'):
        adapter.send(message())
    assert not server.mails


def test_unencrypted_mail_reaches_only_private_addresses(mail, monkeypatch):
    server, adapter = mail('none')
    assert adapter.send(message()) and len(server.mails) == 1

    def resolves(*addresses):
        monkeypatch.setattr(smtp.socket, 'getaddrinfo', lambda *_, **__: [(2, 1, 6, '', (a, 25)) for a in addresses])
    for addresses in (('8.8.8.8',), ('10.0.0.5', '8.8.8.8'), ('::1', '127.0.0.1', '8.8.8.8'), ()):
        resolves(*addresses)
        with pytest.raises(TemporaryFailure, match='provider_config'):
            adapter.send(message())
    resolves('10.0.0.5')
    assert smtp.private_addresses('mail', 25) == ['10.0.0.5'] and ipaddress.ip_address('10.0.0.5').is_private
    assert len(server.mails) == 1


@pytest.mark.parametrize('addresses', [('::1', '127.0.0.1'), ('127.0.0.1', '::1')])
def test_unencrypted_mail_tries_every_private_address(mail, monkeypatch, addresses):
    """A name can lead to IPv6 first while the server answers only on IPv4, as `localhost` does on some machines."""
    server, adapter = mail('none')
    monkeypatch.setattr(smtp.socket, 'getaddrinfo', lambda host, port, *_, **__: [
        (socket.AF_INET6 if ':' in a else socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, port))
        for a in (addresses if host == 'localhost' else (host,))])
    assert adapter.send(message()) and len(server.mails) == 1
    with socket.socket() as reserved:
        reserved.bind(('127.0.0.1', 0))  # Held but never listening, so nothing answers on any of them.
        adapter.port = reserved.getsockname()[1]
        with pytest.raises(TemporaryFailure, match='provider_unavailable'):
            adapter.send(message())
    assert len(server.mails) == 1


@pytest.mark.parametrize('replies,kind,category', [
    ({'RCPT': '550 no such riley@example.test'}, PermanentFailure, 'rejected'),
    ({'RCPT': '554 5.7.1 <riley@example.test>: Relay access denied'}, TemporaryFailure, 'provider_config'),
    ({'RCPT': '550 relay not permitted'}, TemporaryFailure, 'provider_config'),
    ({'RCPT': '550 5.1.1 no such user'}, PermanentFailure, 'rejected'),
    ({'RCPT': '451 greylisted'}, TemporaryFailure, 'rate_limited'),
    ({'BODY': '554 looks like spam'}, PermanentFailure, 'rejected'),
    ({'BODY': '550 5.7.26 This message does not pass authentication checks'}, TemporaryFailure, 'provider_config'),
    ({'BODY': '554 relay denied'}, TemporaryFailure, 'provider_config'),
    ({'BODY': '452 full'}, TemporaryFailure, 'rate_limited'),
    ({'MAIL': '553 not your address'}, TemporaryFailure, 'provider_config'),
    ({'AUTH': '535 bad password secret-phrase'}, TemporaryFailure, 'provider_config'),
    ({'RCPT': None}, TemporaryFailure, 'provider_unavailable'),
])
def test_failures_keep_only_a_category(mail, replies, kind, category):
    server, adapter = mail(replies=replies, adapter={'username': 'queue', 'password': 'secret-phrase'})
    with pytest.raises(kind) as caught:
        adapter.send(message())
    assert caught.value.category == category == str(caught.value)
    assert caught.value.__suppress_context__ and not server.mails
    assert repr(adapter) == 'SmtpAdapter()'


def test_trouble_after_acceptance_is_still_one_delivery(mail):
    server, adapter = mail(replies={'QUIT': None})
    assert adapter.send(message()) and len(server.mails) == 1


@pytest.mark.parametrize('security', ['starttls', 'tls'])
def test_a_slow_server_cannot_outlast_the_workers_claim(mail, monkeypatch, security):
    """Each answer comes in time, but together they would let another run send the same message."""
    monkeypatch.setattr(smtp, 'BUDGET', .5, raising=False)
    server, adapter = mail(security, delay=.2, adapter={'username': 'queue', 'password': 'secret-phrase'})
    with pytest.raises(TemporaryFailure, match='provider_unavailable'):
        adapter.send(message())
    # One command each .2 seconds: the fourth would start after the budget, however slow this machine is.
    assert len(server.commands) <= 3 and not server.mails


def test_the_longest_send_fits_inside_the_claim():
    # After the last command is allowed, only its answer, the message itself and the final answer can follow.
    claim = inspect.signature(notify.Notifier).parameters['lease_seconds'].default
    assert smtp.BUDGET+3*smtp.TIMEOUT < claim


def test_an_unreachable_server_is_retried():
    with socket.create_server(('127.0.0.1', 0)) as listener:
        port = listener.getsockname()[1]
    with pytest.raises(TemporaryFailure, match='provider_unavailable'):
        SmtpAdapter('localhost', port, 'starttls', SENDER, stop_key=STOP, origin=ORIGIN).send(message())


def test_refused_addresses_never_open_a_connection(mail):
    server, adapter = mail(adapter={'allowlist': frozenset({'owner@example.test'})})
    for destination, category in ((TO, 'not_allowlisted'), ('a@b.test\nBcc: x@y.test', 'rejected'),
                                  ('zoë@example.test', 'rejected')):
        with pytest.raises(PermanentFailure, match=category):
            adapter.send(message(destination=destination))
    assert adapter.refuses('owner@example.test') is None
    # A business name cannot add a header or another address.
    server, adapter = mail()
    adapter.send(message(business='Evil\r\nBcc: x@y.test <a@b.test>'))
    assert server.mails[0]['Bcc'] is None and server.mails[0]['From'].addresses[0].addr_spec == SENDER


SETTINGS = {'OPENTURN_EMAIL_PROVIDER': 'smtp', 'OPENTURN_EMAIL_FROM': SENDER, 'OPENTURN_EMAIL_ALLOWLIST': 'everyone',
            'OPENTURN_STOP_KEY': 's'*40, 'OPENTURN_PUBLIC_ORIGIN': ORIGIN, 'OPENTURN_SMTP_HOST': 'mail.example.test',
            'OPENTURN_SMTP_USERNAME': 'queue', 'OPENTURN_SMTP_PASSWORD': 'secret-phrase'}


def configure(monkeypatch, **changes):
    for key, value in {**SETTINGS, **changes}.items():
        monkeypatch.delenv(key, raising=False) if value is None else monkeypatch.setenv(key, value)


def test_settings_select_the_adapter(monkeypatch):
    configure(monkeypatch)
    built = email_message.from_environment()
    assert isinstance(built, SmtpAdapter) and (built.host, built.port, built.security) == (
        'mail.example.test', 587, 'starttls') and built.allowlist is None
    configure(monkeypatch, OPENTURN_SMTP_PORT='', OPENTURN_SMTP_SECURITY='')  # As an unset Compose value arrives.
    assert email_message.from_environment().port == 587
    configure(monkeypatch, OPENTURN_EMAIL_PROVIDER=None)
    assert email_message.from_environment() is None


@pytest.mark.parametrize('changes', [
    {'OPENTURN_EMAIL_PROVIDER': 'sendmail'}, {'OPENTURN_EMAIL_PROVIDER': ''}, {'OPENTURN_SMTP_HOST': None},
    {'OPENTURN_SMTP_HOST': 'mail.example.test/x'}, {'OPENTURN_SMTP_PORT': '0'}, {'OPENTURN_SMTP_PORT': 'x'},
    {'OPENTURN_SMTP_SECURITY': 'ssl'}, {'OPENTURN_SMTP_SECURITY': 'none'}, {'OPENTURN_SMTP_USERNAME': None},
    {'OPENTURN_SMTP_PASSWORD': None}, {'OPENTURN_SMTP_CA': '/missing'}, {'OPENTURN_EMAIL_FROM': 'Queue <q@x.test>'},
    {'OPENTURN_STOP_KEY': None}, {'OPENTURN_EMAIL_ALLOWLIST': None},
])
def test_unsafe_settings_are_refused_without_echoing_them(monkeypatch, changes):
    configure(monkeypatch, **changes)
    with pytest.raises(ValueError) as caught:
        email_message.from_environment()
    assert 'secret-phrase' not in str(caught.value) and 'mail.example.test' not in str(caught.value)


def test_the_owner_can_check_the_settings(mail, monkeypatch, certificate, capsys):
    server, _ = mail()
    configure(monkeypatch, OPENTURN_SMTP_HOST='localhost', OPENTURN_SMTP_PORT=str(server.port),
              OPENTURN_SMTP_CA=certificate)
    assert smtp.main(['test', 'Owner@example.test']) == 0
    assert server.mails[0]['To'] == 'owner@example.test' and 'works' in server.mails[0].get_content()
    server.replies['AUTH'] = '535 wrong secret-phrase'
    assert smtp.main(['test', 'owner@example.test']) == 1
    failed = capsys.readouterr()
    assert 'refused the settings' in failed.err and 'secret-phrase' not in failed.err+failed.out
    assert smtp.main(['test']) == 2 and smtp.main(['test', 'nobody']) == 2
