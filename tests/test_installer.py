"""The installer script and the one-time setup page. No test here starts Docker or a container."""
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

pytest.importorskip('cryptography')  # The demo's own environment does not have it.

from cryptography.fernet import Fernet  # noqa: E402

from backend import accounts  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/'selfhost/openturn'
ORIGIN, PROXY = 'https://queue.example.test', '10.231.77.6'
CODE = 'a'*40
BUSINESS = {'name': 'Fictional clinic', 'open': 9, 'close': 17,
            'calendar': {'timeZone': 'America/Toronto', 'weekdays': [0, 5], 'opening': 540, 'closing': 1020},
            'services': [{'id': 'svc-1', 'name': 'Visit', 'description': '', 'duration': 15, 'enabled': True}],
            'resources': [{'id': 'bay-1', 'name': 'Desk 1', 'staffed': True}]}


@pytest.fixture
def machine(tmp_path):
    """A machine whose `docker` only records what it was asked to do."""
    (tmp_path/'bin').mkdir()
    log = tmp_path/'docker.log'
    log.touch()
    fake = tmp_path/'bin/docker'
    fake.write_text(f'''#!/usr/bin/env bash
printf '%s\\n' "$*" >>"{log}"
case "$*" in
  "compose version --short") echo "${{FAKE_COMPOSE:-2.30.0}}" ;;
  *"backend.create_business"*) command cat >>"{log}"; [ -z "${{FAKE_SILENT:-}}" ] || exit 3
    echo '{{"ok":true,"link":"https://localhost/#password=x"}}'; exit "${{FAKE_REFUSED:-0}}" ;;
  *"setup_page exists") echo "${{FAKE_BUSINESS:-no}}" ;;
  *" ps -aq "*) [ -n "${{FAKE_STOPPED:-}}" ] || echo container ;;
  "inspect container "*) echo running/healthy ;;
  *" psql "*) read -r query; case "$query" in *version_num*) echo 0024 ;; *pg_roles*) echo 5 ;; *to_regclass*) echo t ;; esac ;;
  *"pg_dump"*) echo dump; [ ! -e "${{FAKE_TARGET:-}}" ] || echo "name was reserved" >>"{log}"; exit "${{FAKE_BAD_SAVE:-0}}" ;;
  *"sign-out-all"*) exit "${{FAKE_INTERRUPTED:-0}}" ;;
  *"pg_restore --exit-on-error"*) exit "${{FAKE_BAD_DUMP:-0}}" ;;
  *"tar -C /data -cf"*) echo certificates ;;
  *"up -d"*) [ -z "${{FAKE_DOWN:-}}" ] ;;
esac
''')
    fake.chmod(0o755)
    settings = tmp_path/'settings.env'

    def run(*command, stdin='', **env):
        result = subprocess.run([str(SCRIPT), *command], capture_output=True, text=True, timeout=30, input=stdin,
                                env={'PATH': f'{tmp_path}/bin:{os.environ["PATH"]}', 'OPENTURN_SKIP_BUILD': '1',
                                     'OPENTURN_SETTINGS_FILE': str(settings), **env})
        values = dict(line.split('=', 1) for line in settings.read_text().splitlines()
                      if line and not line.startswith('#')) if settings.exists() else {}
        return result, values, log.read_text()
    return run


def test_the_command_can_be_run_from_a_fresh_checkout():
    """Some machines do not track the executable bit, so ask Git what a clone will get."""
    recorded = subprocess.run(['git', 'ls-files', '-s', 'selfhost/openturn'], cwd=ROOT, capture_output=True, text=True)
    assert recorded.stdout.startswith('100755 ')


def test_install_writes_complete_private_unique_settings(machine, tmp_path):
    result, values, calls = machine('install', '--domain', 'Queue.Example.com')
    assert result.returncode == 0, result.stderr
    assert (tmp_path/'settings.env').stat().st_mode & 0o777 == 0o600
    assert values['OPENTURN_ORIGIN'] == 'https://queue.example.com' and values['OPENTURN_HOSTNAME'] == 'queue.example.com'
    assert values['OPENTURN_CERTIFICATE'] == 'acme' and values['OPENTURN_BIND_ADDRESS'] == '0.0.0.0'
    assert all(values.values())
    generated = [value for key, value in values.items() if key.endswith(('_PASSWORD', '_KEYS', '_KEY', '_ID'))]
    assert len(generated) == len(set(generated)) == 11
    for key, value in values.items():
        if key.endswith('_ID'):
            assert str(UUID(value)) == value and UUID(value).version == 4
        elif key.endswith(('_KEYS', '_KEY')):
            Fernet(value.encode())
        elif key.endswith('_PASSWORD'):
            assert re.fullmatch('[a-f0-9]{48}', value)
    code = re.search(r'https://queue\.example\.com/setup#code=([a-f0-9]{40})\n', result.stdout).group(1)
    assert code not in calls and not any(value in result.stdout+result.stderr+calls for value in generated)
    assert [path.name for path in tmp_path.iterdir() if path.name.startswith('settings')] == ['settings.env']


def test_running_install_again_keeps_the_settings(machine):
    _, first, _ = machine('install', '--local')
    assert first['OPENTURN_ORIGIN'] == 'https://localhost' and first['OPENTURN_BIND_ADDRESS'] == '127.0.0.1'
    again, second, _ = machine('install')
    assert again.returncode == 0 and second == first and '/setup#code=' in again.stdout
    refused, third, _ = machine('install', '--domain', 'other.example.com')
    assert refused.returncode == 1 and 'already configured' in refused.stderr and third == first
    done, _, _ = machine('install', FAKE_BUSINESS='yes')
    assert 'OpenTurn is running at https://localhost' in done.stdout and 'setup#code' not in done.stdout


def test_an_outside_database_is_used_once_configured(machine, tmp_path):
    result, _, calls = machine('install', '--local', '--settings-only')
    assert result.returncode == 0 and 'up -d' not in calls and 'setup#code' not in result.stdout
    with (tmp_path/'settings.env').open('a') as settings:
        settings.write('OPENTURN_DB_HOST=postgres.example.com\n')
    assert machine('install')[0].returncode == 0
    started = [line for line in (tmp_path/'docker.log').read_text().splitlines() if 'up -d' in line]
    assert len(started) == 2 and all('external-database.yaml' in line for line in started)


def test_local_network_address_and_ports(machine):
    _, values, _ = machine('install', '--local', '192.168.1.20', '--https-port', '8443', '--http-port', '8080')
    assert values['OPENTURN_ORIGIN'] == 'https://192.168.1.20:8443' and values['OPENTURN_HOSTNAME'] == '192.168.1.20'
    assert values['OPENTURN_CERTIFICATE'] == 'internal' and values['OPENTURN_BIND_ADDRESS'] == '0.0.0.0'
    assert (values['OPENTURN_HTTPS_PORT'], values['OPENTURN_HTTP_PORT']) == ('8443', '8080')


@pytest.mark.parametrize('address,bind', [('localhost', '127.0.0.1'), ('127.0.0.1', '127.0.0.1'),
                                          ('192.168.1.20', '0.0.0.0'), ('queue.lan', '0.0.0.0')])
def test_only_this_machine_can_reach_a_loopback_install(machine, address, bind):
    assert machine('install', '--local', address)[1]['OPENTURN_BIND_ADDRESS'] == bind


def test_doctor_explains_each_problem(machine, tmp_path):
    machine('install', '--local')
    settings = tmp_path/'settings.env'
    settings.write_text(re.sub('(?m)^OPENTURN_SESSION_KEYS=.*', 'OPENTURN_SESSION_KEYS=', settings.read_text())
                        .replace('=https://localhost', '=https://other.example.com'))
    settings.chmod(0o644)
    result, _, _ = machine('doctor', FAKE_STOPPED='1')
    assert result.returncode == 1
    for problem in ('Other people on this machine', 'OPENTURN_SESSION_KEYS is empty', 'in the settings do not match',
                    'Preparing the database did not finish', 'db is not running', 'web is not running'):
        assert problem in result.stdout, problem
    assert result.stdout.count('PROBLEM') == result.stdout.count('Fix: ') >= 6


def test_doctor_answers_a_program_with_the_same_findings(machine, tmp_path):
    early = machine('doctor', '--json')[0]
    assert early.returncode == 1 and early.stderr == '' and 'not installed' in json.loads(early.stdout)['error']
    machine('install', '--local')
    settings = tmp_path/'settings.env'
    settings.write_text(re.sub('(?m)^OPENTURN_SESSION_KEYS=.*', 'OPENTURN_SESSION_KEYS=', settings.read_text()))
    said, answered = machine('doctor', FAKE_STOPPED='1')[0], machine('doctor', '--json', FAKE_STOPPED='1')[0]
    found = json.loads(answered.stdout)
    assert said.returncode == answered.returncode == 1 and found['ok'] is False
    lines = [{'ok': 'ok       ', 'note': 'note     ', 'problem': 'PROBLEM  '}[c['status']]+c['message']
             + ('\n         Fix: '+c['fix'] if 'fix' in c else '') for c in found['checks']]
    assert '\n'.join(lines) == said.stdout.rsplit('\n', 2)[0]
    assert {c['check'] for c in found['checks']} >= {'docker', 'settings-complete', 'database-prepared', 'db', 'web'}
    assert all(('fix' in c) == (c['status'] == 'problem') for c in found['checks'])
    old = json.loads(machine('doctor', '--json', FAKE_COMPOSE='1.0')[0].stdout)
    assert old['ok'] is False and 'too old' in old['error']
    assert machine('doctor', '--yaml')[0].returncode == 1


def test_the_guide_for_agents_names_every_check():
    script, guide = SCRIPT.read_text(), (ROOT/'docs/agent-setup.md').read_text()
    names = set(re.findall(r'\b(?:good|bad|note) ([a-z][a-z0-9-]+) "', script)) | {'db', 'web', 'jobs', 'proxy'}
    listed = set(re.findall('`([a-z0-9-]+)`', re.search('(?m)^The names are .*', guide).group()))
    assert names == listed


def test_text_becomes_safe_json(tmp_path):
    function = re.search(r'(?ms)^json\(\) \{.*?^\}', SCRIPT.read_text()).group()
    for value in ('plain', 'a "quoted" \\ path\\', 'two\nlines\tand a tab', 'Señal & $(id) `id` %s', 'bell\x07'):
        out = subprocess.run(['bash', '-c', function+'\njson "$1"', 'x', value], capture_output=True, text=True, check=True).stdout
        assert json.loads(out) == value.replace('\x07', '')


def test_doctor_says_how_old_the_last_backup_is(machine, tmp_path):
    def backup():
        return next(c for c in json.loads(machine('doctor', '--json')[0].stdout)['checks'] if c['check'] == 'backup')
    machine('install', '--local')
    assert backup()['status'] == 'note' and 'No backup' in backup()['message']
    assert machine('backup', str(tmp_path/'mine.tar'), FAKE_BAD_SAVE='1')[0].returncode == 1
    assert 'No backup' in backup()['message']  # A failed one does not count.
    assert machine('backup', str(tmp_path/'mine.tar'))[0].returncode == 0
    assert backup() == {'check': 'backup', 'status': 'ok', 'message': 'The last backup was made less than a day ago'}
    for days, status in ((1, 'ok'), (7, 'ok'), (8, 'note')):
        (tmp_path/'.last-backup').write_text(str(int(time.time())-days*86400-60))
        assert backup()['status'] == status and f"{days} day{'s'*(days > 1)} ago" in backup()['message']
    (tmp_path/'.last-backup').write_text('a[$(touch hacked)]')
    assert 'No backup' in backup()['message']
    with (tmp_path/'settings.env').open('a') as settings:
        settings.write('OPENTURN_DB_HOST=postgres.example.com\n')
    assert 'your own PostgreSQL' in backup()['message']


def test_create_business_hands_over_the_file_and_closes_the_setup_page(machine, tmp_path):
    file = tmp_path/'my business.json'
    file.write_text('{"name": "From a file"}')
    early = machine('create-business', str(file), '--json')[0]
    assert early.returncode == 1 and 'not installed' in json.loads(early.stdout)['error']
    assert 'create-business' in machine('install', '--local')[0].stdout
    for given, stdin, sent in (((str(file),), '', 'From a file'), (('-', '--json'), '{"name": "Sent in"}', 'Sent in')):
        (tmp_path/'docker.log').write_text('')
        result, _, calls = machine('create-business', *given, stdin=stdin)
        assert result.returncode == 0 and '#password=x' in result.stdout and sent in calls
        assert calls.splitlines()[-1].endswith('stop setup-page')
        assert ('create_business --json' in calls) == ('--json' in given)
    (tmp_path/'docker.log').write_text('')
    result, _, calls = machine('create-business', str(file), '--json', FAKE_REFUSED='1')
    assert result.returncode == 1 and json.loads(result.stdout) and 'stop setup-page' not in calls
    silent = machine('create-business', str(file), '--json', FAKE_SILENT='1')[0]
    assert silent.returncode == 1 and './openturn doctor' in json.loads(silent.stdout)['error']
    assert machine('create-business', str(file), FAKE_SILENT='1')[0].returncode == 3
    assert './openturn start' in machine('create-business', str(file), FAKE_STOPPED='1')[0].stderr
    for wrong in ((), (str(file), str(file)), (str(tmp_path/'missing.json'),), (str(tmp_path),), (str(file), '--yaml')):
        assert machine('create-business', *wrong)[0].returncode == 1


@pytest.mark.parametrize('arguments', [
    (), ('--domain',), ('--domain', 'localhost'), ('--domain', 'https://queue.example.com'), ('--domain', '203.0.113.4'),
    ('--domain', 'queue.example.com\nOPENTURN_X=1'), ('--domain', '$(id).example.com'), ('--domain', '-a.example.com'),
    ('--domain', 'queue.example.com', '--https-port', '8443'), ('--local', 'a b'), ('--local', 'x/y'),
    ('--local', '--https-port', '0'), ('--local', '--https-port', '65536'), ('--local', '--https-port', '80'),
    ('--local', '--https-port', '443x'), ('--unknown',),
])
def test_unusable_addresses_change_nothing(machine, arguments):
    result, values, calls = machine('install', *arguments)
    assert result.returncode == 1 and result.stderr.startswith('Error: ') and not values
    assert 'up -d' not in calls


def test_old_or_missing_docker_is_explained(machine, tmp_path):
    for version, accepted in (('2.29.9', False), ('1.99', False), ('2.30.0', True), ('v5.3.1', True), ('junk', False)):
        result, values, _ = machine('install', '--local', FAKE_COMPOSE=version)
        assert (result.returncode == 0) is accepted, version
        if not accepted:
            assert 'Docker Compose' in result.stderr and not values
            continue
        (tmp_path/'settings.env').unlink()
    result, _, _ = machine('install', '--local', FAKE_DOWN='1')
    assert result.returncode == 1 and './openturn doctor' in result.stderr


def test_staff_commands_pass_exact_arguments(machine):
    result, _, _ = machine('staff', 'list')
    assert result.returncode == 1 and './openturn install' in result.stderr
    machine('install', '--local')
    for given, passed in [(('add', 'a@example.test', 'admin'), 'add a@example.test --role admin'),
                          (('role', 'a@example.test', 'staff'), 'role a@example.test --role staff'),
                          (('disable', 'a@example.test'), 'disable a@example.test'), (('list',), 'list')]:
        result, _, calls = machine('staff', *given)
        assert result.returncode == 0
        assert calls.splitlines()[-1].endswith('setup python -m backend.accounts --text '+passed)
    for given in ((), ('add', 'a@example.test'), ('list', 'x'), ('disable',), ('delete', 'a@example.test')):
        result, _, calls = machine('staff', *given)
        assert result.returncode == 1 and 'Use: ./openturn staff' in result.stderr


def test_email_commands_need_a_mail_server(machine, tmp_path):
    machine('install', '--local')
    for command in (('test', 'a@example.test'), ('on',)):
        result, _, calls = machine('email', *command)
        assert result.returncode == 1 and 'No mail server is set' in result.stderr and 'email.yaml' not in calls
    with (tmp_path/'settings.env').open('a') as settings:
        settings.write('OPENTURN_SMTP_HOST=mail.example.com\n')
    _, values, calls = machine('email', 'test', 'a@example.test')
    assert 'email.yaml' in calls and calls.splitlines()[-1].endswith('jobs python -m backend.smtp test a@example.test')
    for action, switch in (('on', 'enable'), ('off', 'disable')):
        result, _, calls = machine('email', action)
        assert result.returncode == 0 and calls.splitlines()[-1].endswith(
            f"notify_admin {switch} --tenant {values['OPENTURN_TENANT_ID']} --workspace {values['OPENTURN_WORKSPACE_ID']}")
    assert machine('email')[0].returncode == machine('email', 'test')[0].returncode == 1


def contents(path):
    with tarfile.open(path) as archive:
        return {name: archive.extractfile(name).read() for name in archive.getnames()}


def rewrite(path, files):
    with tarfile.open(path, 'w') as archive:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))


def test_backup_is_private_complete_and_never_overwrites(machine, tmp_path):
    assert machine('backup')[0].returncode == 1  # Nothing is installed.
    machine('install', '--local')
    result, _, _ = machine('backup', str(tmp_path/'mine.tar'))
    assert result.returncode == 0, result.stderr
    assert (tmp_path/'mine.tar').stat().st_mode & 0o777 == 0o600
    saved = contents(tmp_path/'mine.tar')
    assert list(saved) == ['manifest', 'settings.env', 'database.dump', 'certificates.tar']
    assert saved['settings.env'] == (tmp_path/'settings.env').read_bytes() and b'schema 0024\n' in saved['manifest']
    again, _, _ = machine('backup', str(tmp_path/'mine.tar'))
    assert again.returncode == 1 and 'already exists' in again.stderr
    assert machine('backup')[0].returncode == 0 and len(list((tmp_path/'backups').iterdir())) == 1
    assert not list(tmp_path.glob('.openturn-work*'))  # No copy of the secrets is left behind.


def test_a_backup_keeps_its_name_while_it_is_being_made(machine, tmp_path):
    """A dump can take minutes: nothing else may take the name meanwhile, and a failure leaves no empty file."""
    machine('install', '--local')
    target = tmp_path/'mine.tar'
    failed, _, calls = machine('backup', str(target), FAKE_TARGET=str(target), FAKE_BAD_SAVE='1')
    assert failed.returncode == 1 and 'name was reserved' in calls and not target.exists()
    assert machine('backup', str(target))[0].returncode == 0


def test_an_unfinished_restore_is_not_started_by_accident(machine, tmp_path):
    """Restored data with other settings cannot read its own authenticators."""
    machine('install', '--local')
    folder = tmp_path/'my files'
    folder.mkdir()
    kept = folder/'kept.tar'
    machine('backup', str(kept))
    stopped, _, _ = machine('restore', '--yes', str(kept), FAKE_BUSINESS='yes', FAKE_INTERRUPTED='1')
    assert stopped.returncode == 1
    for command in ('start', 'install', 'backup', 'upgrade'):
        result, _, _ = machine(command)
        assert result.returncode == 1 and 'did not finish' in result.stderr, command
    assert 'PROBLEM  A restore did not finish' in machine('doctor')[0].stdout
    again = re.search(r'\./openturn (restore .*kept\.tar)', result.stderr).group(1)
    assert machine(*shlex.split(again), FAKE_BUSINESS='yes')[0].returncode == 0
    assert machine('start')[0].returncode == 0


def test_restore_refuses_a_wrong_file_before_touching_anything(machine, tmp_path):
    machine('install', '--local')
    good = tmp_path/'good.tar'
    machine('backup', str(good))
    files = contents(good)
    damaged = {**files, 'database.dump': b'damped\n'}
    newer = {**files, 'manifest': files['manifest'].replace(b'schema 0024', b'schema 9999')}
    (tmp_path/'text.tar').write_text('not a backup')
    rewrite(tmp_path/'damaged.tar', damaged)
    rewrite(tmp_path/'newer.tar', newer)
    rewrite(tmp_path/'partial.tar', {'manifest': files['manifest']})
    rewrite(tmp_path/'extra.tar', {**files, '../outside': b'x'})
    before = (tmp_path/'docker.log').read_text().count('\n')
    for name, reason in (('text', 'not a complete'), ('damaged', 'is damaged'), ('newer', 'newer OpenTurn'),
                         ('partial', 'not a complete'), ('extra', 'not a complete'), ('absent', 'no file')):
        result, _, _ = machine('restore', '--yes', str(tmp_path/f'{name}.tar'))
        assert result.returncode == 1 and reason in result.stderr, (name, result.stderr)
    unconfirmed, _, _ = machine('restore', str(good))
    assert unconfirmed.returncode == 1 and '--yes' in unconfirmed.stderr
    calls = (tmp_path/'docker.log').read_text().splitlines()[before:]
    assert not [call for call in calls if 'compose -f' in call]
    assert not list(tmp_path.glob('.openturn-work*'))


def test_restore_changes_settings_only_after_the_data_was_read(machine, tmp_path):
    _, first, _ = machine('install', '--local')
    machine('backup', str(tmp_path/'good.tar'))
    settings = tmp_path/'settings.env'
    settings.write_text(settings.read_text().replace(first['OPENTURN_SESSION_KEYS'], 'changed-since'))
    failed, values, calls = machine('restore', '--yes', str(tmp_path/'good.tar'), FAKE_BAD_DUMP='1')
    assert failed.returncode == 1 and 'was not changed' in failed.stderr
    assert values['OPENTURN_SESSION_KEYS'] == 'changed-since' and ' stop proxy' not in calls
    done, values, calls = machine('restore', '--yes', str(tmp_path/'good.tar'), FAKE_BUSINESS='yes')
    assert done.returncode == 0, done.stderr
    assert values == first and settings.stat().st_mode & 0o777 == 0o600
    order = [calls.rindex(step) for step in ('pg_dump', 'pg_restore --exit-on-error', 'stop proxy', 'sign-out-all',
                                             'notify_admin disable', 'up -d --no-build --wait --wait-timeout 240')]
    assert order == sorted(order)  # Nobody can sign in and nothing is sent before old sign-ins and messages are gone.


def private_mail(tmp_path, path, quote=''):
    """Use a mail server whose certificate comes from the owner's own authority."""
    with (tmp_path/'settings.env').open('a') as settings:
        settings.write(f'OPENTURN_SMTP_HOST=mail.example.test\nOPENTURN_SMTP_CA_FILE={quote}{path}{quote}\n')


@pytest.mark.parametrize('quote', ['', '"', "'"])
def test_a_replacement_machine_gets_the_mail_certificate_back(machine, tmp_path, quote):
    """Without that file the sending job cannot start, so a restore on a new machine would stop there."""
    machine('install', '--local')
    original = tmp_path/'old machine/authority.crt'
    original.parent.mkdir()
    original.write_text('the authority\n')
    private_mail(tmp_path, original, quote)
    backup = tmp_path/'kept.tar'
    assert machine('backup', str(backup))[0].returncode == 0
    assert contents(backup)['mail-authority.crt'] == b'the authority\n'

    damaged = tmp_path/'damaged.tar'
    rewrite(damaged, {**contents(backup), 'mail-authority.crt': b'another authority\n'})
    refused, _, _ = machine('restore', '--yes', str(damaged))
    assert refused.returncode == 1 and 'is damaged' in refused.stderr

    (tmp_path/'settings.env').unlink()
    original.unlink()
    done, values, _ = machine('restore', '--yes', str(backup))
    assert done.returncode == 0, done.stderr
    restored = Path(values['OPENTURN_SMTP_CA_FILE'].strip("'"))
    assert restored.parent == tmp_path and restored.read_text() == 'the authority\n'
    assert restored.stat().st_mode & 0o777 == 0o644  # The sending job is an ordinary user in its container.
    assert (tmp_path/'settings.env').read_text().count('\nOPENTURN_SMTP_CA_FILE=') == 1
    assert (tmp_path/'settings.env').stat().st_mode & 0o777 == 0o600

    # What was put back is itself backed up, and restoring twice changes nothing more.
    assert machine('backup', str(tmp_path/'second.tar'))[0].returncode == 0
    assert contents(tmp_path/'second.tar')['mail-authority.crt'] == b'the authority\n'
    again, after, _ = machine('restore', '--yes', str(tmp_path/'second.tar'))
    assert again.returncode == 0 and after == values and len(list(tmp_path.glob('mail-authority-*'))) == 1


def test_restore_keeps_a_mail_certificate_that_is_already_there(machine, tmp_path):
    machine('install', '--local')
    authority = tmp_path/'authority.crt'
    authority.write_text('the authority\n')
    private_mail(tmp_path, authority)
    machine('backup', str(tmp_path/'kept.tar'))
    authority.write_text('the renewed authority\n')
    done, values, _ = machine('restore', '--yes', str(tmp_path/'kept.tar'))
    assert done.returncode == 0 and 'differs from the one in the backup' in done.stdout
    assert values['OPENTURN_SMTP_CA_FILE'] == str(authority) and authority.read_text() == 'the renewed authority\n'
    assert not list(tmp_path.glob('mail-authority-*'))


def test_a_missing_mail_certificate_is_reported_without_losing_the_backup(machine, tmp_path):
    machine('install', '--local')
    private_mail(tmp_path, tmp_path/'absent.crt')
    result, _, _ = machine('backup', str(tmp_path/'kept.tar'))
    assert result.returncode == 0 and 'absent.crt' in result.stderr and 'not in this backup' in result.stderr
    assert 'mail-authority.crt' not in contents(tmp_path/'kept.tar')
    assert machine('restore', '--yes', str(tmp_path/'kept.tar'))[0].returncode == 0
    assert "PROBLEM  The mail server's certificate file" in machine('doctor')[0].stdout
    (tmp_path/'absent.crt').write_text('found again\n')
    assert "The mail server's certificate file" not in machine('doctor')[0].stdout


def test_upgrade_backs_up_adds_new_settings_and_says_how_to_go_back(machine, tmp_path):
    _, first, _ = machine('install', '--local')
    settings = tmp_path/'settings.env'
    settings.write_text(re.sub('(?m)^OPENTURN_STOP_KEY=.*\n', '', settings.read_text()).rstrip('\n'))
    (tmp_path/'.installed-version').write_text('v1.2.3\n')
    result, values, calls = machine('upgrade')
    assert result.returncode == 0, result.stderr
    Fernet(values.pop('OPENTURN_STOP_KEY').encode())
    first.pop('OPENTURN_STOP_KEY')
    assert values == first and calls.rindex('pg_dump') < calls.rindex('up -d')
    (tmp_path/'.installed-version').write_text('v1.2.3\n')
    failed, _, _ = machine('upgrade', FAKE_DOWN='1')
    assert failed.returncode == 1 and 'git checkout v1.2.3' in failed.stderr
    command = re.search(r'\./openturn (restore --yes --discard-current (\S+))', failed.stderr)
    assert Path(command.group(2)).exists() and machine(*command.group(1).split())[0].returncode == 0


def test_a_failed_upgrade_does_not_invent_a_version(machine, tmp_path):
    machine('install', '--local')
    (tmp_path/'.installed-version').unlink()
    failed, _, _ = machine('upgrade', FAKE_DOWN='1')
    assert failed.returncode == 1 and 'git checkout' not in failed.stderr and 'restore --yes' in failed.stderr
    assert b'version unknown' in contents(next((tmp_path/'backups').iterdir()))['manifest']


def test_an_outside_database_is_backed_up_by_its_owner(machine, tmp_path):
    machine('install', '--local')
    with (tmp_path/'settings.env').open('a') as settings:
        settings.write('OPENTURN_DB_HOST=postgres.example.com\n')
    for command in (['backup'], ['upgrade']):
        result, _, calls = machine(*command)
        assert result.returncode == 1 and 'own PostgreSQL' in result.stderr and 'pg_dump' not in calls
    assert machine('upgrade', '--no-backup')[0].returncode == 0


@pytest.mark.parametrize('system,kernel,expected,absent', [
    ('Darwin', '25.1.0', 'sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain',
     'Import-Certificate'),
    ('Linux', '6.8.0-45-generic', 'sudo update-ca-certificates', 'Import-Certificate'),
    ('Linux', '6.6.87.2-microsoft-standard-WSL2', 'Import-Certificate -FilePath', 'security add-trusted-cert'),
])
def test_certificate_says_how_to_trust_it_on_this_system(machine, tmp_path, system, kernel, expected, absent):
    """Saving the file is half the job: the owner is told the command for the machine they are on."""
    (tmp_path/'bin/uname').write_text(f'#!/bin/sh\ncase "$1" in -r) echo "{kernel}" ;; *) echo "{system}" ;; esac\n')
    (tmp_path/'bin/uname').chmod(0o755)
    (tmp_path/'bin/wslpath').write_text('#!/bin/sh\necho "C:\\\\kept\\\\root.crt"\n')
    (tmp_path/'bin/wslpath').chmod(0o755)
    machine('install', '--local')
    saved = tmp_path/'kept root.crt'
    result = machine('certificate', str(saved))[0]
    assert result.returncode == 0, result.stderr
    assert saved.exists() and f'Saved {saved}' in result.stdout
    assert expected in result.stdout and absent not in result.stdout
    # The path is escaped, so a folder with a space in its name still works when pasted.
    if 'microsoft' not in kernel:
        command = next(line for line in result.stdout.splitlines() if expected.split()[1] in line)
        assert str(saved) in shlex.split(command)
    assert 'docs/self-hosting.md' in result.stdout and 'whoever controls this machine' in result.stdout


def wsl(tmp_path, wslpath):
    (tmp_path/'bin/uname').write_text('#!/bin/sh\ncase "$1" in -r) echo 6.6.87.2-microsoft-standard-WSL2 ;; *) echo Linux ;; esac\n')
    (tmp_path/'bin/uname').chmod(0o755)
    (tmp_path/'bin/wslpath').write_text(wslpath)
    (tmp_path/'bin/wslpath').chmod(0o755)


def test_certificate_on_windows_keeps_an_apostrophe_inside_the_quotes(machine, tmp_path):
    """PowerShell ends a single-quoted text at an apostrophe unless it is doubled."""
    wsl(tmp_path, """#!/bin/sh\nprintf '%s\\n' "C:\\\\Users\\\\O'Brien\\\\root.crt"\n""")
    machine('install', '--local')
    result = machine('certificate', str(tmp_path/'root.crt'))[0]
    assert result.returncode == 0, result.stderr
    assert "Import-Certificate -FilePath 'C:\\Users\\O''Brien\\root.crt' -CertStoreLocation Cert:\\LocalMachine\\Root" in result.stdout


def test_certificate_on_windows_without_a_windows_path_says_to_copy_the_file(machine, tmp_path):
    """A Linux path under Import-Certificate would fail on Windows with no hint why."""
    wsl(tmp_path, '#!/bin/sh\nexit 1\n')
    machine('install', '--local')
    saved = tmp_path/'root.crt'
    result = machine('certificate', str(saved))[0]
    assert result.returncode == 0 and saved.exists()
    assert f"-FilePath '{saved}'" not in result.stdout
    assert 'Copy the file to a Windows folder' in result.stdout and "Import-Certificate -FilePath '.\\root.crt'" in result.stdout
    # The command names the file the owner chose, apostrophe included, not a fixed name.
    named = machine('certificate', str(tmp_path/"shop's key.crt"))[0]
    assert named.returncode == 0 and "Import-Certificate -FilePath '.\\shop''s key.crt'" in named.stdout


def test_certificate_on_an_unknown_system_points_to_the_guide(machine, tmp_path):
    (tmp_path/'bin/uname').write_text('#!/bin/sh\necho FreeBSD\n')
    (tmp_path/'bin/uname').chmod(0o755)
    machine('install', '--local')
    result = machine('certificate', str(tmp_path/'root.crt'))[0]
    assert result.returncode == 0 and 'docs/self-hosting.md' in result.stdout
    assert 'security add-trusted-cert' not in result.stdout and 'update-ca-certificates' not in result.stdout


def test_account_results_read_as_sentences():
    assert accounts.readable({'email': 'a@example.test', 'role': 'staff'}) == 'Done: a@example.test is now staff.'
    assert accounts.readable({'email': 'a@example.test'}) == 'Done: a@example.test.'
    assert accounts.readable({'sessionsEnded': 2}) == 'Signed out 2 session(s).'
    assert accounts.readable({'accounts': []}) == 'No accounts yet.'
    shown = accounts.readable({'email': 'a@example.test', 'role': 'admin', 'link': 'https://x/#password=t',
                               'expiresAt': '2026-12-18T00:00:00+00:00'})
    assert shown.endswith('\n\nhttps://x/#password=t') and 'once' in shown
    row = {'email': 'a@example.test', 'role': 'admin', 'enabled': False, 'passwordSet': False, 'twoStep': True}
    assert accounts.readable({'accounts': [row]}) == 'a@example.test  admin  disabled, no password yet, authenticator on'


@pytest.fixture
def setup(postgres_url, monkeypatch):
    pytest.importorskip('psycopg')
    from sqlalchemy import text

    from backend import setup_page
    from backend.domain import uid
    from backend.postgres import PostgresStore
    monkeypatch.setenv('OPENTURN_RUNTIME', 'self-hosted')
    monkeypatch.setenv('OPENTURN_TRUSTED_PROXY', PROXY)
    store, done = PostgresStore(postgres_url, uid(), uid()), []

    def exists(_store):  # The real check is install-wide; other tests share this database.
        with store.engine.connect() as c:
            return c.execute(text('SELECT EXISTS (SELECT FROM openturn.workspaces WHERE tenant_id=:tenant_id)'),
                             store.scope).scalar_one()
    monkeypatch.setattr(setup_page, 'has_business', exists)
    app = setup_page.create_setup_app(store, ORIGIN, hashlib.sha256(CODE.encode()).hexdigest(), lambda: done.append(1))
    email = uid()+'@example.test'

    def submit(source=PROXY, origin=ORIGIN, **changes):
        with TestClient(app, base_url='http://queue.example.test', client=(source, 1)) as client:
            return client.post('/setup', headers={'origin': origin, 'x-openturn-client': '192.0.2.1'},
                               json={'code': CODE, 'email': email, 'business': BUSINESS, **changes})
    yield submit, store, done, exists, email
    with store.engine.begin() as c:
        mine = "SELECT account_id FROM openturn_identity.accounts WHERE email=:email"
        c.execute(text('DELETE FROM openturn_auth.memberships WHERE actor_id IN '
                       f'(SELECT actor_id FROM openturn_auth.actors WHERE subject IN ({mine}))'), {'email': email})
        c.execute(text(f'DELETE FROM openturn_auth.actors WHERE subject IN ({mine})'), {'email': email})
        c.execute(text('DELETE FROM openturn_identity.accounts WHERE email=:email'), {'email': email})
    store.close()


def test_setup_page_creates_the_business_and_administrator_once(setup):
    submit, store, done, exists, email = setup
    r = submit()
    assert r.status_code == 200, r.text
    assert re.fullmatch(r'/#password=[A-Za-z0-9_-]{43}', r.json()['next'])
    assert done and exists(store)
    state = store.get()
    assert [s['name'] for s in state['services']] == ['Visit'] and state['calendar']['timeZone'] == 'America/Toronto'
    assert [(a['email'], a['role'], a['passwordSet']) for a in accounts.members(store)] == [(email, 'admin', False)]
    assert submit().status_code == 409


DESCRIBED = {'name': ' Fictional barbers ', 'administrator': 'owner@example.test', 'timeZone': 'America/Toronto',
             'openDays': ['Saturday', 'Monday'], 'opens': '09:15', 'closes': '17:30',
             'changedDates': [{'date': '2027-12-25', 'closed': True, 'reason': 'Christmas'}],
             'services': [{'name': 'Haircut', 'minutes': 30}, {'name': 'Shave', 'minutes': 15, 'offered': False}],
             'bays': [{'name': 'Chair 1'}, {'name': 'Chair 2', 'open': False}]}


@pytest.fixture
def described(setup, monkeypatch, capsys):
    from backend import create_business
    _, store, _, exists, email = setup
    monkeypatch.setattr(create_business, 'has_business', exists)
    for name, value in {'OPENTURN_AUTH_ORIGIN': ORIGIN, 'OPENTURN_TENANT_ID': store.scope['tenant_id'],
                        'OPENTURN_WORKSPACE_ID': store.scope['workspace_id'],
                        'OPENTURN_OPERATOR_POSTGRES_URL': 'postgresql+psycopg://owner:hidden@db/openturn'}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(create_business, 'PostgresStore', lambda *_args, **_kwargs: store)

    def create(*options, raw=None, **changes):
        source = json.dumps({**DESCRIBED, 'administrator': email, **changes}).encode() if raw is None else raw
        monkeypatch.setattr('sys.stdin', SimpleNamespace(buffer=io.BytesIO(source)))
        code = create_business.main(list(options))
        return code, capsys.readouterr()
    return create, store, exists, email


def test_a_file_creates_the_business_and_administrator_once(described):
    create, store, exists, email = described
    code, said = create('--json')
    result = json.loads(said.out)
    assert code == 0 and result['ok'] and result['business'] == 'Fictional barbers' and result['administrator'] == email
    assert re.fullmatch(re.escape(ORIGIN)+r'/#password=[A-Za-z0-9_-]{43}', result['link']) and result['expiresAt']
    state = store.get()
    assert (state['calendar']['opening'], state['calendar']['closing'], state['open'], state['close']) == (555, 1050, 9, 18)
    assert state['calendar']['weekdays'] == [0, 5] and state['calendar']['timeZone'] == 'America/Toronto'
    assert [(x['date'], x['closed'], x['reason']) for x in state['calendar']['exceptions']] == [('2027-12-25', True, 'Christmas')]
    assert [(s['name'], s['duration'], s['enabled']) for s in state['services']] == [('Haircut', 30, True), ('Shave', 15, False)]
    assert [(b['name'], b['staffed']) for b in state['lanes']] == [('Chair 1', True), ('Chair 2', False)]
    assert [(a['email'], a['role'], a['passwordSet']) for a in accounts.members(store)] == [(email, 'admin', False)]
    code, said = create('--json')
    assert code == 1 and 'reset-password' in json.loads(said.out)['error']


def test_a_file_that_does_not_fit_creates_nothing_and_says_where(described):
    create, store, exists, _ = described
    bay = {'name': 'x'}
    for changes, field in [({'name': ' '}, 'name'), ({'administrator': 'nobody'}, 'administrator'), ({'timeZone': 'UTC+3'}, 'timeZone'),
                           ({'openDays': ['Mon']}, 'openDays.0'), ({'opens': '9am'}, 'opens'), ({'closes': '09:00'}, ''),
                           ({'openDays': ['Monday', 'Monday']}, ''), ({'changedDates': [{'date': '2027-02-30', 'closed': True}]}, ''),
                           ({'changedDates': [{'date': '2027-02-03', 'closed': False}]}, ''), ({'services': []}, 'services'),
                           ({'services': [{'name': 'x', 'minutes': 4}]}, 'services.0.minutes'),
                           ({'services': [{'name': 'x', 'minutes': 5, 'offered': False}]}, ''),
                           ({'opens': '17:15'}, ''), ({'bays': [bay]*7}, 'bays'), ({'bays': ['x']}, 'bays.0'), ({'password': 'x'}, 'password')]:
        code, said = create('--json', **changes)
        problems = json.loads(said.out)['problems']
        assert code == 1 and field in [p['field'] for p in problems] and all(p['problem'] for p in problems), changes
    for raw in (b'', b'{', b'\xff', b'[]', b'['*50_000, b' '*100_001):
        code, said = create('--json', raw=raw)
        assert code == 1 and json.loads(said.out)['ok'] is False, raw[:9]
    code, said = create(name='', opens='9am')
    assert code == 1 and said.out == '' and '  name: ' in said.err and '  opens: Give a 24-hour time' in said.err
    assert not exists(store)


def test_a_taken_address_leaves_no_business_behind(described):
    create, store, exists, email = described
    from sqlalchemy import text
    with store.engine.begin() as c:
        c.execute(text('INSERT INTO openturn_identity.accounts(account_id,email) VALUES (gen_random_uuid(),:email)'), {'email': email})
    code, said = create('--json')
    assert code == 1 and json.loads(said.out)['ok'] is False and not exists(store)


def test_a_failure_never_shows_the_database_address(described, monkeypatch):
    from backend import create_business

    def broken(*_args, **_kwargs):
        raise RuntimeError('postgresql://owner:hidden@db')
    monkeypatch.setattr(create_business, 'PostgresStore', broken)
    for options in ((), ('--json',)):
        code, said = described[0](*options)
        assert code == 1 and 'hidden' not in said.out+said.err and './openturn doctor' in said.out+said.err


def test_the_example_in_the_guide_is_accepted():
    from backend.create_business import read
    example = re.search(r'```json\n(\{\n.*?\n\})\n```', (ROOT/'docs/agent-setup.md').read_text(), re.S).group(1)
    assert read(example.encode()).configuration()['name'] == 'Corner Barbers'


def test_setup_page_tells_a_taken_address_by_its_kind_and_shows_only_page_wording(setup, monkeypatch):
    from backend.domain import Exists
    from backend.text import say
    submit, store, _done, _exists, _ = setup

    def fails(error):
        def initialize(*_args, **_kwargs):
            raise error
        monkeypatch.setattr(store, 'initialize', initialize)
        return submit()
    taken, other = fails(accounts.Taken('Esse endereço tem conta.')), fails(ValueError('It is already wrong.'))
    assert (taken.status_code, taken.json()) == (409, {'error': 'Esse endereço tem conta.'})
    assert (other.status_code, other.json()) == (422, {'error': say('setup.invalid')})
    address = fails(accounts.Refused('Endereço inválido.'))
    assert (address.status_code, address.json()) == (422, {'error': 'Endereço inválido.'})
    # The store's own message is written for whoever runs the install; the page gets the catalogue's.
    populated = fails(Exists('Workspace already exists or is populated; initialization/import will not overwrite it.'))
    assert (populated.status_code, populated.json()) == (409, {'error': say('setup.exists')})


def test_setup_page_starts_in_the_install_language(monkeypatch):
    from backend import setup_page
    from backend import text as wording
    monkeypatch.setenv('OPENTURN_RUNTIME', 'self-hosted')
    monkeypatch.setenv('OPENTURN_TRUSTED_PROXY', PROXY)
    monkeypatch.setattr(wording, '_active', {'code': 'en', 'table': {}, 'pages': {}})
    app = setup_page.create_setup_app(None, ORIGIN, 'x', lambda: None)
    with TestClient(app, base_url='http://queue.example.test', client=(PROXY, 1)) as client:
        def get(path):
            return client.get(path, headers={'x-openturn-client': '192.0.2.1'})
        assert '<html lang="en">' in get('/setup').text
        wording.set_language('es', {'setup.invalid': 'Revise los datos.'})
        assert '<html lang="es">' in get('/setup').text
        refused = client.post('/setup', headers={'origin': ORIGIN, 'x-openturn-client': '192.0.2.1'}, json={})
        assert (refused.status_code, refused.json()) == (422, {'error': 'Revise los datos.'})


def test_setup_page_refuses_wrong_codes_callers_and_details(setup):
    submit, store, done, exists, _ = setup
    assert submit(code='b'*40).status_code == 403
    assert submit(origin='https://attacker.test').status_code == 403
    assert submit(source='10.231.77.2').status_code == 403
    for changes in ({'business': {**BUSINESS, 'close': 9}}, {'business': {**BUSINESS, 'services': []}},
                    {'email': 'not an address'}, {'extra': 1}):
        r = submit(**changes)
        assert r.status_code == 422 and CODE not in r.text
    # An address that cannot be an account must not leave a business nobody can sign in to.
    assert not exists(store) and not done


def test_setup_page_process_needs_its_own_settings(monkeypatch, capsys):
    from backend import setup_page
    for name in list(os.environ):
        if name.startswith('OPENTURN_') and not name.startswith('OPENTURN_TEST_'):
            monkeypatch.delenv(name)
    assert setup_page.main() == 1 and 'self-hosted' in capsys.readouterr().err
    monkeypatch.setenv('OPENTURN_RUNTIME', 'self-hosted')
    assert setup_page.main() == 1 and './openturn install' in capsys.readouterr().err
