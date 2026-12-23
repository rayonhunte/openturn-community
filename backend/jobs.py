"""Run the cleanup and sending jobs every minute for a self-hosted install.

    python -m backend.jobs            # run until stopped
    python -m backend.jobs healthy    # exit 0 when every job has worked recently

Each job is its own short-lived process and is given only its own database login. A failed job is reported
and tried again the next minute; it never stops the others.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

INTERVAL, TIMEOUT, STALE = 60, 50, 300
# Settings every job needs. Anything not named here or in its own list never reaches a job.
COMMON = ('PATH', 'PYTHONDONTWRITEBYTECODE', 'PYTHONUNBUFFERED', 'OPENTURN_RUNTIME', 'OPENTURN_DB_HOST',
          'OPENTURN_DB_NAME', 'OPENTURN_DB_CA')
JOBS = {
    'business-cleanup': (('backend.retention', 'run', '--job', 'business'), 
                         ('OPENTURN_MAINTENANCE_POSTGRES_URL', 'OPENTURN_TICKET_RETENTION_DAYS')),
    'sign-in-cleanup': (('backend.retention', 'run', '--job', 'auth'), ('OPENTURN_AUTH_CLEANUP_POSTGRES_URL',)),
    'messages': (('backend.notify', 'run'),
                 ('OPENTURN_NOTIFIER_URL', 'OPENTURN_NOTIFY_DAILY_CAP', 'OPENTURN_EMAIL_PROVIDER',
                  'OPENTURN_EMAIL_FROM', 'OPENTURN_EMAIL_ALLOWLIST', 'OPENTURN_PUBLIC_ORIGIN', 'OPENTURN_STOP_KEY',
                  'RESEND_API_KEY', 'OPENTURN_SMTP_HOST', 'OPENTURN_SMTP_PORT', 'OPENTURN_SMTP_SECURITY',
                  'OPENTURN_SMTP_USERNAME', 'OPENTURN_SMTP_PASSWORD', 'OPENTURN_SMTP_CA',
                  'OPENTURN_LANGUAGE')),  # The emails it writes are in the install's language.
}


def directory():
    return Path(os.environ.get('OPENTURN_JOBS_STATE', '/tmp'))


def environment(name):
    return {key: os.environ[key] for key in (*COMMON, *JOBS[name][1]) if key in os.environ}


def run(name):
    """One attempt. Output stays quiet on success; jobs already redact what they print on failure."""
    try:
        result = subprocess.run([sys.executable, '-m', *JOBS[name][0]], env=environment(name), timeout=TIMEOUT,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        print(f'{name}: stopped after {TIMEOUT} seconds; will retry.', flush=True)
        return False
    if result.returncode:
        detail = ' '.join((result.stderr or result.stdout).split())[-500:]
        print(f'{name}: failed; will retry. {detail}', flush=True)
        return False
    (directory()/f'openturn-job-{name}').touch()
    return True


def healthy():
    try:
        return all(time.time() - (directory()/f'openturn-job-{name}').stat().st_mtime < STALE for name in JOBS)
    except OSError:
        return False


def stopped(_signum, _frame):
    raise SystemExit(0)  # Also ends a running job: subprocess.run kills its child on the way out.


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv) == ['healthy']:
        return 0 if healthy() else 1
    signal.signal(signal.SIGTERM, stopped)
    signal.signal(signal.SIGINT, stopped)
    print('Jobs started.', flush=True)
    while True:
        started = time.monotonic()
        for name in JOBS:
            run(name)
        time.sleep(max(1, INTERVAL - (time.monotonic() - started)))


if __name__ == '__main__':
    raise SystemExit(main())
