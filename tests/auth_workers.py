"""Spawned secure API workers with independent engines and explicit race barriers."""
import os

from fastapi.testclient import TestClient
from pg_workers import CONTEXT, Worker
from sqlalchemy import event, text
from test_auth import Provider, unit_app

from backend.auth import Auth
from backend.postgres import PostgresStore


def auth_worker(pipe, url, scope, config, subject, provider_session, cookie):
    store = None
    try:
        store = PostgresStore(url, **scope)
        provider = Provider()
        provider.subject, provider.provider_session = subject, provider_session
        auth = Auth(store, config, provider)
        with TestClient(unit_app(store, auth=auth), base_url=config.origin) as client:
            client.cookies.set(config.cookie, cookie)
            pipe.send({'phase': 'started', 'pid': os.getpid()})
            while True:
                request = pipe.recv()
                if request == {'op': 'stop'}:
                    return
                with store.engine.connect() as c:
                    pid = c.execute(text('SELECT pg_backend_pid()')).scalar_one()
                pipe.send({'phase': 'ready', 'backend_pid': pid})
                if pipe.recv() != 'go':
                    return
                held = False

                def pause(c, cursor, statement, params, context, many):
                    nonlocal held
                    if held or not request.get('hold'):
                        return
                    if ((request['op'] == 'command' and 'FROM openturn.workspaces' in statement
                         and 'FOR UPDATE' in statement) or
                            (request['op'] == 'revoke' and 'DELETE FROM openturn_auth.sessions' in statement)):
                        held = True
                        pipe.send({'phase': 'held'})
                        assert pipe.recv() == 'continue'

                event.listen(store.engine, 'after_cursor_execute', pause)
                before = provider.renewals
                try:
                    if request['op'] == 'revoke':
                        auth.provision(subject, 'staff', enabled=False)
                        status, body = 200, {'revoked': True}
                    elif request['op'] == 'command':
                        r = client.post('/api/command', headers={'Origin': config.origin,
                            'x-openturn-csrf': auth.csrf(cookie), 'idempotency-key': request['key']},
                            json=request['json'])
                        status, body = r.status_code, r.json()
                    else:
                        r = client.get('/auth/session')
                        status, body = r.status_code, r.json()
                    pipe.send({'phase': 'response', 'status': status, 'body': body,
                               'renewals': provider.renewals-before})
                finally:
                    event.remove(store.engine, 'after_cursor_execute', pause)
    except (EOFError, BrokenPipeError):
        pass
    except BaseException as error:
        pipe.send({'phase': 'fatal', 'error': type(error).__name__})
        raise
    finally:
        if store:
            store.close()
        pipe.close()


class AuthWorker(Worker):
    def __init__(self, store, auth, provider, cookie):
        self.closed, self.expected_termination = False, False
        self.pipe, child = CONTEXT.Pipe()
        self.process = CONTEXT.Process(target=auth_worker, args=(child,
            store.engine.url.render_as_string(hide_password=False), store.scope, auth.config,
            provider.subject, provider.provider_session, cookie))
        self.process.start()
        child.close()
        try:
            self.pid = self.receive('started')['pid']
        except BaseException:
            self.close(check_exit=False)
            raise
