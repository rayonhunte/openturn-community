"""Issue #6: real roles, independent jobs, failure recovery and retention boundaries."""

import json
import os
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("psycopg")
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_guests import access as access
from test_guests import guest_headers, joined, own
from test_tenant_isolation import restricted as restricted
from test_tenant_isolation import tenants as tenants

from backend.auth import digest
from backend.domain import RuleError, uid
from backend.guests import Guests
from backend.maintenance import Maintenance
from backend.pg_config import local_url
from backend.retention import AuthCleanup


@pytest.fixture
def workers(tenants, postgres_url):
    owner = tenants[0]
    rows = []
    for cls, group in ((Maintenance, "openturn_maintenance"), (AuthCleanup, "openturn_auth_cleanup")):
        role, password = "openturn_retention_" + uid().replace("-", ""), secrets.token_hex(24)
        with owner.engine.begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
            c.exec_driver_sql(f"GRANT {group} TO {role}")
        url = local_url(postgres_url).set(username=role, password=password).render_as_string(hide_password=False)
        rows.append((role, cls(url), url))
    yield rows[0][1], rows[1][1], rows[0][2], rows[1][2]
    for role, worker, _ in rows:
        worker.close()
        with owner.engine.begin() as c:
            c.exec_driver_sql(f"DROP ROLE {role}")


def expire(owner, *, ago="1 second"):
    assert ago in ("1 second", "10 minutes")
    with owner.engine.begin() as c:
        c.execute(
            text(
                f"UPDATE openturn.workspaces SET expires_at=clock_timestamp()-interval '{ago}' "
                "WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"
            ),
            owner.scope,
        )


def marker(owner):
    with owner.engine.begin() as c:
        return dict(
            c.execute(
                text(
                    "SELECT cleanup_generation,cleanup_attempts,cleanup_blocked,generation_token,version "
                    "FROM openturn.workspaces WHERE tenant_id=:tenant_id AND workspace_id=:workspace_id"
                ),
                owner.scope,
            )
            .mappings()
            .one()
        )


def test_job_runs_in_a_separate_process_without_api_and_preserves_neighbor(tenants, workers):
    a, b, *_ = tenants
    business, _, business_url, auth_url = workers
    before_b, version = b.get(), a.get()["version"]
    expire(a)
    env = {
        **os.environ,
        "OPENTURN_MAINTENANCE_POSTGRES_URL": business_url,
        "OPENTURN_AUTH_CLEANUP_POSTGRES_URL": auth_url,
    }
    result = subprocess.run(
        [sys.executable, "-m", "backend.retention", "run"], env=env, capture_output=True, text=True, timeout=90
    )
    assert result.returncode == 0, "Independent cleanup process did not complete"
    report = json.loads(result.stdout)
    assert len(report["jobs"]) == 2 and all(v["complete"] for v in report["jobs"])
    assert business.run()["processed"] == 0
    m = marker(a)
    assert m["cleanup_generation"] == m["generation_token"] and m["version"] == version + 1
    assert a.get()["tickets"] == [] and b.get() == before_b


def test_opportunistic_expired_marker_does_not_hide_pending_publication_cleanup(access, workers):
    a, _, _, _, _, entries, browser = access
    client = browser()
    ticket = joined(client, entries[0])
    secret = client.post(
        f"/guest/{entries[0]}/tickets/{ticket}/recovery", headers=guest_headers(client), json={}
    ).json()["secret"]
    expire(a)
    assert a.get()["expired"]  # Existing snapshot scrub, before the independent job.
    assert marker(a)["cleanup_generation"] is None
    assert workers[0].run()["complete"]
    with a.engine.begin() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM openturn_auth.publications WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == 0
        )
        assert (
            c.execute(
                text("SELECT count(*) FROM openturn_auth.guest_links WHERE digest=:d"), {"d": digest(secret)}
            ).scalar_one()
            == 0
        )
    assert client.get("/public/" + entries[0] + "/board").status_code == 404


def test_reset_fences_public_entry_recovery_receipt_and_completion(access, workers):
    a, _, _, _, _, entries, browser = access
    c, other = browser(), browser()
    ticket = joined(c, entries[0])
    generation = own(c, entries[0])["generation"]
    secret = c.post(f"/guest/{entries[0]}/tickets/{ticket}/recovery", headers=guest_headers(c), json={}).json()[
        "secret"
    ]
    expire(a)
    workers[0].sweep()
    fresh = a.reset(False)
    assert fresh["session"] != generation and marker(a)["cleanup_generation"] is None
    assert c.get("/public/" + entries[0] + "/catalog").status_code == 404
    assert other.post("/guest/claim", headers=guest_headers(other), json={"secret": secret}).status_code == 404
    with a.engine.begin() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.publications WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == 0
        )
    # Re-publication creates a different URL, not a reactivation of the old route.
    with a.engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO openturn_auth.publications
            (tenant_id,workspace_id,entry_id,guest_enabled,board_enabled)
            VALUES (:tenant_id,:workspace_id,:entry,true,false)"""),
            {**a.scope, "entry": secrets.token_hex(16)},
        )
    assert c.get("/public/" + entries[0] + "/catalog").status_code == 404


def test_reset_of_published_unexpired_workspace_removes_publication(access):
    a, _, _, _, _, entries, browser = access
    c = browser()
    assert c.get("/public/" + entries[0] + "/catalog").status_code == 200
    a.reset(False)
    assert c.get("/public/" + entries[0] + "/catalog").status_code == 404


def test_busy_earlier_workspace_does_not_starve_due_neighbor(tenants, workers):
    a, b, *_ = tenants
    expire(a)
    expire(b)
    with a.atomic():
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(workers[0].sweep, 1).result(10) == 1
        assert marker(b)["cleanup_generation"] == marker(b)["generation_token"]
    assert workers[0].sweep() == 1


def test_two_independent_workers_expire_each_generation_once(tenants, workers):
    a, b, *_ = tenants
    expire(a)
    expire(b)
    duplicate = Maintenance(workers[2])
    versions = [marker(s)["version"] for s in (a, b)]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda w: w.sweep(), [workers[0], duplicate]))
        assert sum(results) == 2
        assert [marker(s)["version"] for s in (a, b)] == [v + 1 for v in versions]
    finally:
        duplicate.close()


def test_failed_workspace_rolls_back_isolated_and_exact_generation_retry(tenants, workers, monkeypatch):
    a, b, *_ = tenants
    expire(a)
    expire(b)
    worker = workers[0]
    original = worker.clean

    def broken(c, row):
        original(c, row)
        if str(row["tenant_id"]) == a.scope["tenant_id"]:
            raise RuleError("fictional private failure", 500)

    with monkeypatch.context() as m:
        m.setattr(worker, "clean", broken)
        result = worker.run()
    assert result["failures"] == 1 and not result["complete"] and result["blocked"] == 1
    state = marker(a)
    assert state["cleanup_generation"] is None and state["cleanup_attempts"] == 1
    assert marker(b)["cleanup_generation"] == marker(b)["generation_token"]
    with a.engine.begin() as c:
        assert (
            c.execute(text("SELECT count(*) FROM openturn.tickets WHERE tenant_id=:tenant_id"), a.scope).scalar_one()
            > 0
        )
        assert (
            c.execute(
                text("SELECT category FROM openturn.cleanup_failures WHERE tenant_id=:tenant_id"), a.scope
            ).scalar_one()
            == "permanent"
        )
    assert (
        worker.retry(**{"tenant": a.scope["tenant_id"], "workspace": a.scope["workspace_id"], "generation": uid()})[
            "resetFailures"
        ]
        == 0
    )
    assert (
        worker.retry(a.scope["tenant_id"], a.scope["workspace_id"], str(state["generation_token"]))["resetFailures"]
        == 1
    )
    assert worker.run()["complete"]


def test_transient_target_retries_are_bounded_and_survive_new_runner(tenants, workers, monkeypatch):
    a = tenants[0]
    expire(a)
    worker = workers[0]

    def broken(*_):
        raise RuleError("private detail", 503)

    with monkeypatch.context() as m:
        m.setattr(worker, "clean", broken)
        for attempt in range(1, 4):
            assert worker.sweep() == 0
            assert marker(a)["cleanup_attempts"] == attempt
            with a.engine.begin() as c:
                c.execute(
                    text(
                        "UPDATE openturn.workspaces SET cleanup_retry_at=clock_timestamp()-interval '1 second' "
                        "WHERE tenant_id=:tenant_id"
                    ),
                    a.scope,
                )
    restarted = Maintenance(workers[2])
    try:
        assert restarted.sweep() == 0 and restarted.status()["blocked"] == 1
    finally:
        restarted.close()


def test_lost_commit_acknowledgement_does_not_double_expire(tenants, workers, monkeypatch):
    a = tenants[0]
    expire(a)
    worker = workers[0]
    original = worker.engine.dialect.do_commit
    from psycopg import OperationalError

    before = marker(a)["version"]
    lost = False

    def commit(connection):
        nonlocal lost
        original(connection)
        if not lost:
            lost = True
            getattr(connection, "driver_connection", connection).close()
            raise OperationalError("fictional lost acknowledgement")

    with monkeypatch.context() as m:
        m.setattr(worker.engine.dialect, "do_commit", commit)
        worker.sweep()
    assert worker.sweep() == 0
    assert marker(a)["version"] == before + 1


def test_expiring_one_workspace_preserves_shared_guest_identity_and_neighbor_rights(access, workers):
    a, _, _, _, _, entries, browser = access
    c = browser()
    joined(c, entries[0])
    other = joined(c, entries[1])
    expire(a)
    workers[0].sweep()
    workers[1].sweep()
    assert [t["id"] for t in own(c, entries[1])["tickets"]] == [other]
    assert c.get("/guest/" + entries[0] + "/tickets").status_code == 404


def test_private_job_deletes_only_expired_records_without_api(access, workers):
    a, _, auth, *_ = access
    c, alive = access[-1](), access[-1]()
    dead_digest = digest(c.cookies.get(Guests(auth).cookie))
    live_digest = digest(alive.cookies.get(Guests(auth).cookie))
    with a.engine.begin() as conn:
        conn.execute(
            text("""UPDATE openturn_auth.guest_sessions SET created_at=clock_timestamp()-interval '2 days',
            expires_at=clock_timestamp()-interval '1 second' WHERE digest=:d"""),
            {"d": dead_digest},
        )
    report = workers[1].run()
    assert report["processed"] >= 1 and report["complete"]
    with a.engine.begin() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.guest_sessions WHERE digest=:d"), {"d": dead_digest}
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM openturn_auth.guest_sessions WHERE digest=:d"), {"d": live_digest}
            ).scalar_one()
            == 1
        )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT tokens FROM openturn_auth.sessions",
        "SELECT provider_session FROM openturn_auth.sessions",
        "SELECT digest FROM openturn_auth.guest_sessions",
        "SELECT issuer FROM openturn_auth.actors",
        "UPDATE openturn_auth.memberships SET role='admin'",
        "SET ROLE openturn_api",
        "SET ROLE openturn_maintenance",
        "SELECT * FROM openturn.tickets",
    ],
)
def test_auth_cleanup_has_no_impersonation_or_token_authority(workers, sql):
    with pytest.raises(DBAPIError), workers[1].engine.begin() as c:
        c.exec_driver_sql(sql)


def test_auth_cleanup_cannot_delete_or_modify_live_session(access, workers):
    _, _, auth, *_ = access
    c = access[-1]()
    d = digest(c.cookies.get(Guests(auth).cookie))
    with workers[1].engine.begin() as conn:
        assert conn.execute(text("DELETE FROM openturn_auth.guest_sessions")).rowcount == 0
    with workers[1].engine.begin() as conn:
        assert conn.execute(text("UPDATE openturn_auth.guest_sessions SET guest_id=:id"), {"id": uid()}).rowcount == 0
    assert c.get("/guest/session").status_code == 200
    assert d


def test_cleanup_diagnostics_prune_after_seven_days_and_stale_runs_are_visible(tenants, workers):
    a = tenants[0]
    business = workers[0]
    with a.engine.begin() as c:
        c.execute(
            text("""INSERT INTO openturn.cleanup_runs(run_id,job,status,started_at) VALUES
            (:old,'business','failed',clock_timestamp()-interval '8 days'),
            (:stale,'business','running',clock_timestamp()-interval '10 minutes')"""),
            {"old": uid(), "stale": uid()},
        )
    assert business.status()["staleRuns"] == 1 and business.status()["attention"]
    business.run()
    with a.engine.begin() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM openturn.cleanup_runs WHERE started_at<clock_timestamp()-interval '7 days'")
            ).scalar_one()
            == 0
        )
        assert (
            c.execute(text("SELECT count(*) FROM openturn.cleanup_runs WHERE status='interrupted'")).scalar_one() >= 1
        )


def test_cli_rejects_bad_configuration_without_echoing_secret(tmp_path):
    env = {**os.environ, "OPENTURN_MAINTENANCE_POSTGRES_URL": "private-invalid-fixture"}
    result = subprocess.run(
        [sys.executable, "-m", "backend.retention", "run", "--job", "business"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    leaked = any(v in result.stderr + result.stdout for v in ("private-invalid-fixture", "Traceback", "sqlalchemy"))
    assert not leaked


def test_api_cannot_assume_cleanup_role_even_via_set_role(access):
    a, _, auth, *_ = access
    role = auth.store.engine.url.username
    with a.engine.begin() as c:
        c.exec_driver_sql(f"GRANT openturn_auth_cleanup TO {role} WITH INHERIT FALSE")
    try:
        with pytest.raises(ValueError, match="unprivileged"):
            auth.validate_runtime()
    finally:
        with a.engine.begin() as c:
            c.exec_driver_sql(f"REVOKE openturn_auth_cleanup FROM {role}")


def test_retention_notice_is_public_and_excludes_workspace_data(restricted):
    response = restricted[2].get("/retention-policy")
    assert response.status_code == 200
    assert "seven days" in response.text and "backups" in response.text and "five minutes" in response.text
    assert "Morgan" not in response.text and "OT-101" not in response.text
    for wrong in ("demo", "HunteInvest", "simulated", "notification delivery"):  # A real business's customers read this.
        assert wrong.lower() not in response.text.lower(), wrong


def test_process_crash_rolls_back_children_and_later_job_recovers(tenants, workers):
    a = tenants[0]
    expire(a)
    code = """
import os
from backend.maintenance import Maintenance
class Crash(Maintenance):
    def clean(self,c,row):
        super().clean(c,row)
        os._exit(17)
Crash(os.environ['OPENTURN_MAINTENANCE_POSTGRES_URL']).run()
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "OPENTURN_MAINTENANCE_POSTGRES_URL": workers[2]},
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 17
    assert marker(a)["cleanup_generation"] is None
    with a.engine.begin() as c:
        assert (
            c.execute(text("SELECT count(*) FROM openturn.tickets WHERE tenant_id=:tenant_id"), a.scope).scalar_one()
            > 0
        )
        c.execute(
            text(
                "UPDATE openturn.cleanup_runs SET started_at=clock_timestamp()-interval '6 minutes' WHERE status='running'"
            )
        )
    assert workers[0].run()["complete"]


@pytest.mark.parametrize("job", [0, 1])
@pytest.mark.parametrize("via_group", [False, True])
def test_cleanup_startup_rejects_inherited_or_direct_token_grants(tenants, workers, job, via_group):
    a = tenants[0]
    worker = workers[job]
    role = worker.engine.url.username
    group = "openturn_token_grant_" + uid().replace("-", "")
    target = group if via_group else role
    with a.engine.begin() as c:
        if via_group:
            c.exec_driver_sql(f"CREATE ROLE {group} NOLOGIN")
            c.exec_driver_sql(f"GRANT {group} TO {role} WITH INHERIT FALSE")
        c.exec_driver_sql(f"GRANT SELECT(tokens) ON openturn_auth.sessions TO {target}")
    try:
        with pytest.raises(ValueError, match="token"):
            type(worker)(workers[job + 2])
    finally:
        with a.engine.begin() as c:
            c.exec_driver_sql(f"REVOKE SELECT(tokens) ON openturn_auth.sessions FROM {target}")
            if via_group:
                c.exec_driver_sql(f"DROP ROLE {group}")


def test_expired_auth_rows_allow_row_locks_but_not_actual_update(access, workers):
    a, _, auth, *_ = access
    client = access[-1]()
    key = digest(client.cookies.get(Guests(auth).cookie))
    with a.engine.begin() as c:
        c.execute(
            text("""UPDATE openturn_auth.guest_sessions SET created_at=clock_timestamp()-interval '2 days',
            expires_at=clock_timestamp()-interval '1 second' WHERE digest=:key"""),
            {"key": key},
        )
    with pytest.raises(DBAPIError), workers[1].engine.begin() as c:
        c.execute(text("UPDATE openturn_auth.guest_sessions SET guest_id=:id"), {"id": uid()})
    assert workers[1].sweep() >= 1


@pytest.mark.parametrize("deadline", ["idle", "absolute", "pending", "disabled"])
def test_independent_auth_job_enforces_staff_deadlines(access, workers, deadline):
    from test_guests import staff_a

    a, _, auth, *_ = access
    staff = staff_a(access)
    key = digest(staff.cookies.get(auth.config.cookie))
    with a.engine.begin() as c:
        if deadline == "disabled":
            c.execute(text("UPDATE openturn_auth.actors SET enabled=false"))
        else:
            expression = {
                "idle": "activity_at=clock_timestamp()-interval '31 minutes'",
                "absolute": "created_at=clock_timestamp()-interval '2 hours',expires_at=clock_timestamp()-interval '1 second'",
                "pending": "tenant_id=NULL,workspace_id=NULL,admission_at=clock_timestamp()-interval '6 minutes'",
            }[deadline]
            c.execute(text(f"UPDATE openturn_auth.sessions SET {expression} WHERE digest=:key"), {"key": key})
    report = workers[1].run()
    assert report["processed"] >= 1 and report["complete"]
    with a.engine.begin() as c:
        assert (
            c.execute(text("SELECT count(*) FROM openturn_auth.sessions WHERE digest=:key"), {"key": key}).scalar_one()
            == 0
        )


def test_auth_job_skips_locked_expired_session_and_reports_backlog(access, workers):
    a, _, auth, *_ = access
    client = access[-1]()
    key = digest(client.cookies.get(Guests(auth).cookie))
    with a.engine.begin() as c:
        c.execute(
            text("""UPDATE openturn_auth.guest_sessions SET created_at=clock_timestamp()-interval '2 days',
            expires_at=clock_timestamp()-interval '1 second' WHERE digest=:key"""),
            {"key": key},
        )
    with a.engine.begin() as c:
        c.execute(text("SELECT guest_id FROM openturn_auth.guest_sessions WHERE digest=:key FOR UPDATE"), {"key": key})
        with ThreadPoolExecutor(max_workers=1) as pool:
            report = pool.submit(workers[1].run).result(10)
        assert not report["complete"] and report["pending"] >= 1
    assert workers[1].run()["complete"]


def test_cli_database_outage_retries_three_times_without_leaking_credentials():
    private = "fictional-private-password"
    env = {
        **os.environ,
        "OPENTURN_MAINTENANCE_POSTGRES_URL": f"postgresql+psycopg://unused:{private}@127.0.0.1:1/openturn_disposable_unreachable",
    }
    result = subprocess.run(
        [sys.executable, "-m", "backend.retention", "run", "--job", "business"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 1
    error = json.loads(result.stderr)
    assert error == {"job": "business", "error": "transient", "attempts": 3}
    leaked = private in result.stderr + result.stdout or "Traceback" in result.stderr
    assert not leaked


def test_original_business_maintenance_cli_remains_usable(tenants, workers):
    expire(tenants[0])
    result = subprocess.run(
        [sys.executable, "-m", "backend.maintenance"],
        env={**os.environ, "OPENTURN_MAINTENANCE_POSTGRES_URL": workers[2]},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert len(report["jobs"]) == 1 and report["jobs"][0]["job"] == "business"
    assert report["jobs"][0]["processed"] == 1

@pytest.mark.parametrize("job", [0, 1])
def test_status_does_not_hide_a_new_failure_behind_recent_success(workers, monkeypatch, job):
    worker = workers[job]
    assert worker.run()["complete"]

    def fail(*_):
        raise RuleError("fictional private detail", 500)

    with monkeypatch.context() as m:
        m.setattr(worker, "sweep", fail)
        with pytest.raises(RuleError):
            worker.run()
    status = worker.status()
    assert status["attention"], "A later failed invocation must not be hidden by a recent success"
    assert status["failedRuns"] >= 1
    key = "OPENTURN_MAINTENANCE_POSTGRES_URL" if job == 0 else "OPENTURN_AUTH_CLEANUP_POSTGRES_URL"
    result = subprocess.run(
        [sys.executable, "-m", "backend.retention", "status", "--job", worker.job],
        env={**os.environ, key: workers[job + 2]}, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["jobs"][0]["failedRuns"] >= 1
    assert not worker.run()["attention"]  # A subsequent completed pass acknowledges recovery.


@pytest.mark.parametrize("aal", ["aal1", "aal2"])
def test_admin_pending_without_factors_reports_real_overdue_age(access, workers, aal):
    from test_guests import staff_a

    a, _, auth, *_ = access
    staff = staff_a(access)
    key = digest(staff.cookies.get(auth.config.cookie))
    assert workers[1].run()["complete"]
    with a.engine.begin() as c:
        c.execute(text("UPDATE openturn_auth.memberships SET role='admin' WHERE tenant_id=:tenant_id"), a.scope)
        c.execute(text("""UPDATE openturn_auth.sessions SET aal=:aal,factors='[]',
            admission_at=clock_timestamp()-interval '11 minutes',activity_at=clock_timestamp()
            WHERE digest=:key"""), {"aal": aal, "key": key})
    status = workers[1].status()
    assert status["pending"] >= 1
    assert status["oldestOverdueSeconds"] >= 360, "Pending administrator MFA uses the five-minute deadline"
    assert status["attention"]
    assert workers[1].run()["complete"]
