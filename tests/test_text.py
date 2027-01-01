"""The server's wording comes from one catalogue, so it can be translated without touching code."""
import ast
import json
import re
from pathlib import Path

import pytest

from backend import contacts, text
from backend.text_en import EN
from backend.text_en_access import ACCESS
from backend.text_en_desk import DESK

BACKEND = Path(__file__).resolve().parent.parent / 'backend'
CATALOGUE = {'text.py', 'text_en.py', 'text_en_access.py', 'text_en_desk.py'}
# Read by whoever runs the install, or shown only on HunteInvest's hosted demo site: these stay English.
OPERATOR = {
    '__main__.py', 'accounts.py', 'auth_cli.py', 'create_business.py', 'jobs.py', 'notify.py', 'notify_admin.py', 'pg_cli.py',
    'pg_config.py', 'resend.py', 'runtime.py', 'selfhost.py', 'smtp.py', 'workspace_cli.py',  # commands, startup
    'about.py', 'configuration.py', 'demo_hosting.py', 'waitlist.py',  # the hosted demo site and its sample data
}
# A refusal a page shows: every one of these takes its message from the catalogue, in every file.
REFUSALS = {'RuleError', 'reject', 'Capacity', 'Limited', 'NoSandbox', 'Refused', 'Taken'}
# Calls whose text goes to a log, a terminal or a startup failure.
QUIET = {'ValueError', 'Exists', 'RuntimeError', 'TypeError', 'KeyError', 'SystemExit', 'print', 'debug', 'info', 'warning',
         'error', 'exception', 'critical', 'add_argument', 'ArgumentParser', 'add_parser', 'getLogger', 'say'}
# Statements for the database, which this code writes in capitals. Never trusted where text is spoken.
SQL = re.compile(r'\s*(SELECT|INSERT|UPDATE|DELETE|WITH|CREATE|ALTER|DROP|GRANT|REVOKE|SET|DO|LOCK|NOTIFY)\b')
READS = re.compile(r'[A-Z][a-z]+ [a-z]+|[a-z]+ [a-z]+ [a-z]+|[A-Z][a-z]+ \{\}|\{\} [a-z]+')
MARKUP = re.compile(r'>[^<>{}]*[A-Za-z][^<>{}]*</')  # Words between tags, in a page the server builds.
SPOKEN = {'error', 'reason', 'message', 'detail', 'notice'}
CODE = re.compile(r'[a-z0-9_-]*')  # One lower-case word is a code a page looks up, such as 'paused'.
# Names and technical labels, not sentences for a translator.
KEPT = {
    'Secure runtime', 'OpenTurn authenticator',  # Names.
    'Bearer {}',  # A header.
    'Local SQLite via SQLAlchemy · no Postgres / RLS', 'Local SQLite demo sandbox · no Postgres / RLS',
    'Disposable local PostgreSQL via SQLAlchemy · no actor authorization / RLS',
    'PostgreSQL · verified actor access; ', 'Disposable local PostgreSQL · verified actor access; ',  # Storage labels.
    'Cycle tune-up', 'A smoother ride, from brakes to gears.', 'Safety check',
    'A quick, expert once-over for your bike.', 'Bike fitting', 'Get comfortable. Find your perfect fit.',  # Demo sample.
}
DEMO_POLICY = 'OpenTurn controlled demo retention policy'  # The hosted demo's own notice, in app.py.


def name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, 'id', '')


def tree(path: Path):
    top = ast.parse(path.read_text())
    parent = {}
    for node in ast.walk(top):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return top, parent


def above(node, parent):
    while node in parent:
        node = parent[node]
        yield node


def literals(top, parent):
    """Every piece of text written into the code, as (node, text); an f-string counts once, with {} for values."""
    documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    notes = {node.body[0].value for node in ast.walk(top) if isinstance(node, documented) and node.body
             and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(top):
        if isinstance(node, ast.JoinedStr):
            yield node, ''.join(v.value if isinstance(v, ast.Constant) else '{}' for v in node.values)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in notes
              and not isinstance(parent.get(node), ast.JoinedStr)):
            yield node, node.value


def spoken(node, parent) -> bool:
    """Whether text sits where people will read it whatever its length: a ticket update's message, or the
    error, reason, message, detail or notice a response carries."""
    below = node
    for holder in above(node, parent):
        if isinstance(holder, ast.Subscript) and holder.slice is below:
            return False  # A field's name, as in ticket["number"], not text.
        if isinstance(holder, ast.Call) and name(holder) == 'emit':
            if below in holder.args[3:] or below in holder.keywords and below.arg == 'message':
                return True
        if isinstance(holder, ast.Dict) and any(
                value is below and isinstance(key, ast.Constant) and key.value in SPOKEN
                for key, value in zip(holder.keys, holder.values, strict=True)):
            return True
        below = holder
    return False


def wording(file: str, path: Path | None = None) -> list[str]:
    """Sentences in a file that people would read and that do not come from the catalogue."""
    top, parent = tree(path or BACKEND / file)
    found = []
    for node, value in literals(top, parent):
        calls = [name(n) for n in above(node, parent) if isinstance(n, ast.Call)]
        refusal = bool(calls) and calls[0] in REFUSALS
        if 'say' in calls or value in KEPT or value.startswith(DEMO_POLICY):
            continue
        quiet = bool(set(calls) & QUIET)
        placed = not quiet and spoken(node, parent) and not CODE.fullmatch(value)
        if SQL.match(value) and not (refusal or placed):
            continue
        if ((refusal or placed) and re.search('[A-Za-z]', value) or MARKUP.search(value)
                or not quiet and READS.search(value)):
            found.append(f'{file}:{node.lineno}: {" ".join(value.split())[:80]}')
    return found


def files() -> list[str]:
    return sorted(p.name for p in BACKEND.glob('*.py') if p.name not in CATALOGUE)


def refusals(file: str) -> list[str]:
    """Refusals written out in a file, whoever the file is for."""
    top, parent = tree(BACKEND / file)
    found = []
    for node, value in literals(top, parent):
        calls = [name(n) for n in above(node, parent) if isinstance(n, ast.Call)]
        if calls and calls[0] in REFUSALS and re.search('[A-Za-z]', value):
            found.append(f'{file}:{node.lineno}: {value[:80]}')
    return found


def test_say_fills_each_part_once_and_fails_loudly(monkeypatch):
    monkeypatch.setitem(text.EN, 'test.greeting', 'Hello {name}, ticket {ticket}.')
    assert text.say('test.greeting', name='{ticket}', ticket=7) == 'Hello {ticket}, ticket 7.'
    with pytest.raises(KeyError):
        text.say('test.greeting', name='Ada')
    with pytest.raises(KeyError):
        text.say('test.absent')


def test_a_translation_replaces_what_it_covers_and_the_rest_stays_english(monkeypatch):
    monkeypatch.setitem(text.EN, 'test.greeting', 'Hello {name}.')
    monkeypatch.setitem(text.EN, 'test.other', 'Still English.')
    monkeypatch.setattr(text, '_active', {'code': 'en', 'table': {}})
    assert text.language() == 'en'
    text.set_language('pt-BR', {'test.greeting': 'Olá {name}.'})
    assert (text.language(), text.say('test.greeting', name='Ada'), text.say('test.other')) == (
        'pt-BR', 'Olá Ada.', 'Still English.')
    text.set_language()
    assert (text.language(), text.say('test.greeting', name='Ada')) == ('en', 'Hello Ada.')


@pytest.mark.parametrize('code,table', [
    ('pt', {'test.unknown': 'x'}),  # Not an entry.
    ('pt', {'test.greeting': 'Olá {person}.'}),  # A part the English entry never supplies.
    ('pt', {'test.greeting': 7}),
    ('Português', {}), ('', {}),
])
def test_a_translation_that_does_not_fit_is_refused_whole(monkeypatch, code, table):
    monkeypatch.setitem(text.EN, 'test.greeting', 'Hello {name}.')
    monkeypatch.setattr(text, '_active', {'code': 'en', 'table': {}})
    with pytest.raises(ValueError):
        text.set_language(code, table)
    assert (text.language(), text.say('test.greeting', name='Ada')) == ('en', 'Hello Ada.')


def test_the_scan_finds_wording_where_it_is_still_written_out():
    assert any('Join the hosted waitlist' in found for found in wording('waitlist.py'))
    assert len(wording('smtp.py')) > 3


@pytest.mark.parametrize('line', [
    "emit(s, t, 'arrived', f'{t[\"number\"]} checked in.')",  # A ticket update, which also becomes an email.
    "emit(s, t, 'ready', message='now ready')",
    "emit(s, t, 'ready', 'Ready')",
    "JSONResponse({'error': 'Gone.'}, status_code=410)",
    "result = {'ticketId': None, 'reason': 'Bay paused'}",
    "DONE = '<h1>Done</h1>'",
    "raise RuleError('No.', 404)",
    "label = 'no message yet'",
    "NOTE = 'Call first'",
    "label = f'Bay {number:02}'",
    "x = {'error': 'Set a password first.'}",  # Opens with a word the database also uses.
    "x = {'error': 'Create a demo org to continue.'}",
    "x = {'notice': 'Do not reply to this message.'}",
    "emit(s, t, 'k', 'Update received for you.')",
    "x = {'message': 'Lock this ticket'}",
    "x = {'error': 'SELECT a seat first.'}",
    "NOTE = 'Update your details before you arrive.'",
    "raise Refused('Enter a valid email address.')",
    "note = f'{count} left'",
])
def test_the_scan_finds_short_wording_by_where_it_sits(tmp_path, line):
    sample = tmp_path / 'sample.py'
    sample.write_text(line + '\n')
    assert len(wording('sample.py', sample)) == 1


@pytest.mark.parametrize('line', [
    "emit(s, t, 'arrived', say('event.arrived', ticket=t['number']))",
    "JSONResponse({'error': say('request.failed')}, status_code=500)",
    "JSONResponse({'error': str(error)}, status_code=422)",
    "page = f'<title>{escape(say(\"stop.title\"))}</title><style>{STYLE}</style>'",
    "row = {'status': 'pending', 'kind': 'joined', 'reason': 'paused', 'message': event['message']}",
    "print(json.dumps({'error': 'Removal failed; verify the target.'}))",
    "c.execute(text('UPDATE openturn.tickets SET status=:status WHERE ticket_id=:ticket'))",
    "FIND = 'SELECT number FROM openturn.tickets WHERE status = :status'",
    "raise ValueError('The configured business does not exist. Create it first.')",
])
def test_the_scan_leaves_catalogue_wording_codes_and_operator_text_alone(tmp_path, line):
    sample = tmp_path / 'sample.py'
    sample.write_text(line + '\n')
    assert wording('sample.py', sample) == []


def test_no_refusal_is_written_out_anywhere():
    assert [found for file in files() for found in refusals(file)] == []


def test_pages_emails_and_notices_take_their_wording_from_the_catalogue():
    assert [found for file in files() if file not in OPERATOR for found in wording(file)] == []


def early(top, parent) -> list[int]:
    """Lines where say() would run as the module loads: anywhere but inside the body of a function.
    A decorator, a default and a return annotation belong to a function but run when it is defined."""
    lines = []
    for node in ast.walk(top):
        if not (isinstance(node, ast.Call) and name(node) == 'say'):
            continue
        below, deferred = node, False
        for holder in above(node, parent):
            if isinstance(holder, (ast.FunctionDef, ast.AsyncFunctionDef)) and below in holder.body:
                deferred = True
            elif isinstance(holder, ast.Lambda) and below is holder.body:
                deferred = True
            below = holder
        if not deferred:
            lines.append(node.lineno)
    return lines


def test_wording_is_read_when_needed_never_when_a_module_loads(tmp_path):
    sample = tmp_path / 'sample.py'
    sample.write_text("TOP = say('a.b')\n\n@route(say('a.c'))\ndef one(x=say('a.d')) -> say('a.e'):\n"
                      "    return say('a.f')\n\nclass Two:\n    label = say('a.g')\n"
                      "    def three(self):\n        @wrap(say('a.h'))\n        def four():\n            pass\n"
                      "        return lambda: say('a.i')\n\nlater = lambda x=say('a.j'): x\n")
    assert sorted(early(*tree(sample))) == [1, 3, 4, 4, 8, 15]
    assert [f'{file}:{line}' for file in files() for line in early(*tree(BACKEND / file))] == []


def test_every_entry_is_used_and_every_call_supplies_its_parts():
    used, faults = set(), []
    for file in files():
        top, parent = tree(BACKEND / file)
        used |= {value for _node, value in literals(top, parent)}
        for node in ast.walk(top):
            if not (isinstance(node, ast.Call) and name(node) == 'say' and node.args):
                continue
            key = node.args[0]
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue  # Chosen at run time from names written elsewhere in the code, which `used` covers.
            if key.value not in EN:
                faults.append(f'{file}:{node.lineno}: no entry {key.value}')
            elif all(k.arg for k in node.keywords) and {k.arg for k in node.keywords} != text.parts(EN[key.value]):
                faults.append(f'{file}:{node.lineno}: parts differ for {key.value}')
    assert faults == []
    assert sorted(set(EN) - used) == []


def test_the_catalogue_has_one_entry_per_name_and_no_markup():
    assert len(EN) == len(DESK) + len(ACCESS) > 100
    for file in ('text_en_access.py', 'text_en_desk.py'):
        table = next(n for n in ast.walk(ast.parse((BACKEND / file).read_text())) if isinstance(n, ast.Dict))
        names = [k.value for k in table.keys]
        assert len(names) == len(set(names)), file
    assert [key for key, value in EN.items() if re.search('[<>]', value) or not value.strip()] == []
    assert [key for key in EN if not re.fullmatch(r'[a-z][a-z0-9]*(\.[a-z][a-z0-9_]*)+', key)] == []


def test_a_translated_consent_notice_gets_a_version_of_its_own(monkeypatch):
    monkeypatch.setattr(text, '_active', {'code': 'en', 'table': {}})
    english = {(lasting, known): contacts.notice(b'k' if known else None, persistent=lasting)
               for lasting in (False, True) for known in (False, True)}
    assert {n['noticeVersion'] for n in english.values()} == {
        'draft-1', 'draft-1-returning', 'draft-4-hosted', 'draft-4-hosted-returning'}
    entry = contacts.CALENDAR_NOTICES[True][1]
    text.set_language('pt-BR', {entry: 'Opcional.'})
    first = contacts.notice(b'k', persistent=True)
    assert first['notice'] == 'Opcional.' and re.fullmatch(r'draft-4-hosted-returning\.pt-BR\.[0-9a-f]{6}', first['noticeVersion'])
    assert contacts.notice(None, persistent=True) == english[True, False]  # Not translated: the English record.
    text.set_language('pt-BR', {entry: 'Opcional, revisto.'})
    second = contacts.notice(b'k', persistent=True)
    assert second['noticeVersion'] != first['noticeVersion'] and len(second['noticeVersion']) <= 40
    with pytest.raises(ValueError):
        text.set_language('pt-BRAZIL', {})  # A longer code would not fit the stored version.


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setattr(text, '_active', {'code': 'en', 'table': {}, 'pages': {}})


def test_an_install_names_its_language_and_english_needs_no_file(tmp_path, english):
    (tmp_path/'es.json').write_text(json.dumps({
        'server': {'setup.exists': 'Esta instalación ya tiene un negocio.'}, 'pages': {'status.waiting': 'En espera'}}))
    text.install_language({'OPENTURN_LANGUAGE': ' es '}, tmp_path)
    assert (text.language(), text.say('setup.exists'), text.pages()) == (
        'es', 'Esta instalación ya tiene un negocio.', {'status.waiting': 'En espera'})
    assert '<html lang="es">' in text.shell() and 'lang="en"' not in text.shell()
    for unset in ({}, {'OPENTURN_LANGUAGE': ''}, {'OPENTURN_LANGUAGE': 'en'}):  # The folder holds no en.json.
        text.install_language(unset, tmp_path)
        assert (text.language(), text.pages(), text.say('setup.exists')) == ('en', {}, EN['setup.exists'])
        assert '<html lang="en">' in text.shell()


@pytest.mark.parametrize('code,content', [
    ('fr', {'server': {}}),  # No file of that name.
    ('es', '{not json'),
    ('es', ['server']),
    ('es', {'server': {}, 'pages': {}, 'extra': {}}),
    ('es', {'server': []}),
    ('es', {'server': {'test.unknown': 'x'}}),
    ('es', {'server': {'setup.exists': 'Ya existe {name}.'}}),
    # A part the program would not fill, whatever it is spelt with: it would be sent as it stands.
    ('es', {'server': {'email.footer.stop': 'Deje de recibir: {Enlace}'}}),
    ('es', {'server': {'setup.exists': 'Ya existe {año}.'}}),
    ('es', {'server': {'setup.exists': 'Ya existe {}.'}}),
    # A part left out or left open: an email would go out without its stop link.
    ('es', {'server': {'email.footer.stop': 'Deje de recibir'}}),
    ('es', {'server': {'email.footer.stop': 'Deje de recibir: {link'}}),
    ('es', {'server': {'email.footer.stop': 'Deje de recibir: {link}}'}}),
    ('es', {'pages': {'status.waiting': 7}}),
    ('../es', {'server': {}}),  # Would reach the file below if the code were used as a path.
    ('ES', {'server': {}}), ('español', {'server': {}}),
])
def test_a_language_that_cannot_be_used_stops_the_program_and_names_the_setting(tmp_path, english, code, content):
    (tmp_path/'es.json').write_text(content if isinstance(content, str) else json.dumps(content))
    (tmp_path/'inner').mkdir()
    with pytest.raises(ValueError, match='OPENTURN_LANGUAGE'):
        text.install_language({'OPENTURN_LANGUAGE': code}, tmp_path/'inner' if '/' in code else tmp_path)
    assert (text.language(), text.pages()) == ('en', {})


SHIPPED = sorted(path.stem for path in text.LANGUAGES.glob('*.json'))


def test_spanish_ships_with_the_app_and_reaches_the_image():
    root = BACKEND.parent
    assert 'es' in SHIPPED
    assert '!languages/*.json' in (root/'.dockerignore').read_text().splitlines()
    assert 'COPY languages ./languages' in (root/'Dockerfile').read_text().splitlines()


@pytest.mark.parametrize('code', SHIPPED)
def test_a_shipped_language_fits_and_leaves_nothing_the_server_says_in_english(code, english):
    server, pages = text.read(code)
    text.set_language(code, server, pages)
    assert sorted(set(EN) - set(server)) == []
    assert [key for key, wording in server.items()
            if not wording.strip() or text.parts(wording) != text.parts(EN[key])] == []
    assert [key for key in server if '\u2014' in server[key] or server[key].count('\n') != EN[key].count('\n')] == []
    assert pages and text.say('setup.exists') != EN['setup.exists']


def test_pages_start_in_the_install_language_and_can_ask_for_their_wording(tmp_path, english):
    from fastapi.testclient import TestClient

    from backend import stop
    from backend.app import create_app
    from backend.storage import SQLiteStore
    with TestClient(create_app(SQLiteStore(tmp_path/'t.sqlite')), base_url='http://127.0.0.1:4317') as client:
        assert '<html lang="en">' in client.get('/').text and client.get('/api/language').json() == {}
        assert b'<html lang="en">' in stop.page('x').body
        text.set_language('es', {}, {'status.waiting': 'En espera'})
        page = client.get('/')
        assert '<html lang="es">' in page.text and page.headers['content-type'].startswith('text/html')
        assert client.get('/api/language').json() == {'status.waiting': 'En espera'}
        assert b'<html lang="es">' in stop.page('x').body


def test_only_the_job_that_writes_to_customers_is_told_the_language(monkeypatch):
    from backend import jobs
    monkeypatch.setenv('OPENTURN_LANGUAGE', 'es')
    assert {name for name in jobs.JOBS if 'OPENTURN_LANGUAGE' in jobs.environment(name)} == {'messages'}
    compose = (BACKEND.parent/'selfhost'/'compose.yaml').read_text()
    passed = [block.split(':')[0].strip() for block in re.split(r'\n(?=  [a-z-]+:\n)', compose)
              if 'OPENTURN_LANGUAGE: ${OPENTURN_LANGUAGE:-en}' in block]
    assert passed == ['web', 'jobs', 'setup-page']


def test_the_job_that_writes_emails_names_a_language_it_cannot_use(tmp_path):
    import os
    import subprocess
    import sys
    result = subprocess.run(
        [sys.executable, '-m', 'backend.notify', 'run'], cwd=BACKEND.parent, capture_output=True, text=True, timeout=60,
        env={'PATH': os.environ['PATH'], 'OPENTURN_LANGUAGE': 'fr', 'OPENTURN_RUNTIME': 'self-hosted',
             'OPENTURN_NOTIFIER_URL': 'postgresql+psycopg://a:b@127.0.0.1:1/openturn_disposable_x'})
    assert result.returncode != 0 and 'OPENTURN_LANGUAGE' in result.stderr and 'languages/fr.json' in result.stderr


def test_an_email_never_carries_the_demo_note_whatever_language_wrote_the_update(english):
    from backend import outbox
    spanish = text.read('es')[0]
    written = {'en': EN['event.joined'] + ' ' + EN['event.simulated'],
               'es': spanish['event.joined'] + ' ' + spanish['event.simulated']}
    for now in ('en', 'es'):
        text.set_language(now, spanish if now == 'es' else {})
        for was, message in written.items():
            sent = outbox.body({'message': message})
            assert EN['event.simulated'] not in sent and spanish['event.simulated'] not in sent, (was, now)
            assert sent == (EN if was == 'en' else spanish)['event.joined']


@pytest.mark.parametrize('code,usable', [
    ('es', True), ('pt-BR', True), ('es-419', True), ('zh-Hans', True), ('fil', True),
    # A browser refuses these, so the pages would stay in English while the emails did not.
    ('es-MEX', False), ('es-1', False), ('es-mx', False), ('es-MX-x', False), ('e', False),
])
def test_a_language_code_is_one_a_browser_accepts_too(tmp_path, english, code, usable):
    (tmp_path/f'{code}.json').write_text(json.dumps({'server': {'setup.exists': 'x'}}))
    if usable:
        text.install_language({'OPENTURN_LANGUAGE': code}, tmp_path)
        assert (text.language(), text.say('setup.exists')) == (code, 'x') and len(text.edition('setup.exists')) <= 16
    else:
        with pytest.raises(ValueError, match='OPENTURN_LANGUAGE'):
            text.install_language({'OPENTURN_LANGUAGE': code}, tmp_path)
        assert text.language() == 'en'
