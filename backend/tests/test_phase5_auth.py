"""Phase 5 – multi-user: local accounts with hashed passwords, roles enforced on the API, project roles,
per-user audit log, sessions, cross-site protection, the SSO seam, the database record store and the
migration of existing file projects."""
import importlib
import json
import os

import pytest
from sqlalchemy import select, update

PW = {"admin": "Kx7-site-2026!", "vic": "Rq2-read-2026!", "eve": "Tm5-build-2026!",
      "cal": "Pz8-check-2026!", "ann": "Wb4-sign-2026!"}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    data = tmp_path_factory.mktemp("p5auth")
    old = {k: os.environ.get(k) for k in ("EVAQ_DATA_DIR", "EVAQ_AUTH", "EVAQ_RECORDS", "EVAQ_NEW_PASSWORD")}
    os.environ.update(EVAQ_DATA_DIR=str(data), EVAQ_AUTH="1", EVAQ_RECORDS="db")
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    # first administrator from the command line (password from the environment, not an argument)
    from evaq.auth import cli

    os.environ["EVAQ_NEW_PASSWORD"] = PW["admin"]
    assert cli.main(["create-user", "--username", "admin", "--name", "Site Admin", "--role", "approver", "--admin"]) == 0
    os.environ.pop("EVAQ_NEW_PASSWORD")
    yield dict(main=main, data=data, client=TestClient(main.app))
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    importlib.reload(main)


def _login(client, user):
    r = client.post("/api/auth/login", json={"username": user, "password": PW[user]})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def team(env):
    c = env["client"]
    adm = _login(c, "admin")
    names = {"vic": ("Vic Viewer", "viewer"), "eve": ("Eve Engineer", "engineer"), "cal": ("Cal Checker", "checker"),
             "ann": ("Ann Approver", "approver")}
    for u, (name, role) in names.items():
        r = c.post("/api/auth/users", headers=adm, json={"username": u, "name": name, "role": role, "password": PW[u]})
        assert r.status_code == 200, r.text
    h = {u: _login(c, u) for u in names}
    h["admin"] = adm
    users = {u["username"]: u for u in c.get("/api/auth/users", headers=adm).json()}
    return dict(h=h, users=users)


def test_sign_in_required_and_public_paths(env):
    c = env["client"]
    assert c.get("/api/health").status_code == 200
    st = c.get("/api/auth/status").json()
    assert st["enabled"] is True and st["user"] is None and st["records"] == "db"
    r = c.get("/api/projects")
    assert r.status_code == 401 and r.json()["code"] == "auth_required"
    assert c.get("/api/projects", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


def test_passwords_hashed_and_policy(env, team):
    from evaq import db

    eng = env["main"].auth_svc.engine
    with eng.connect() as conn:
        rows = conn.execute(select(db.users.c.username, db.users.c.password_hash)).all()
    for u, h in rows:
        assert h.startswith("scrypt$") and PW[u] not in h
    raw = (env["data"] / "evaq.db").read_bytes()
    assert not any(p.encode() in raw for p in PW.values())
    c, adm = env["client"], team["h"]["admin"]
    r = c.post("/api/auth/users", headers=adm, json={"username": "short", "name": "S", "role": "viewer",
                                                    "password": "abc"})
    assert r.status_code == 422
    r = c.post("/api/auth/users", headers=adm, json={"username": "eve", "name": "Dup", "role": "viewer",
                                                    "password": "Another-pass-99"})
    assert r.status_code == 409


def test_wrong_password_and_lockout(env, team):
    c = env["client"]
    r = c.post("/api/auth/login", json={"username": "vic", "password": "nope-nope-nope"})
    assert r.status_code == 401 and "token" not in r.text
    assert c.post("/api/auth/login", json={"username": "ghost", "password": "x" * 12}).status_code == 401
    for _ in range(4):
        c.post("/api/auth/login", json={"username": "vic", "password": "nope-nope-nope"})
    r = c.post("/api/auth/login", json={"username": "vic", "password": PW["vic"]})
    assert r.status_code == 429  # locked even with the right password
    from evaq import db

    with env["main"].auth_svc.engine.begin() as conn:
        conn.execute(update(db.users).where(db.users.c.username == "vic").values(locked_until=None))
    assert c.post("/api/auth/login", json={"username": "vic", "password": PW["vic"]}).status_code == 200
    log = c.get("/api/auth/audit", headers=team["h"]["admin"]).json()
    assert any(e["action"] == "auth.failed" for e in log) and any(e["action"] == "auth.locked" for e in log)


def test_only_admins_manage_users(env, team):
    c = env["client"]
    for u in ("vic", "eve", "ann"):
        assert c.get("/api/auth/users", headers=team["h"][u]).status_code == 403
        assert c.post("/api/auth/users", headers=team["h"][u],
                      json={"username": "x" + u, "name": "X", "role": "approver", "password": "Whatever-pass-1"}
                      ).status_code == 403
    me = c.get("/api/auth/me", headers=team["h"]["eve"]).json()
    assert me["username"] == "eve" and me["role"] == "engineer" and "password_hash" not in me


@pytest.fixture(scope="module")
def project(env, team):
    c, h = env["client"], team["h"]
    assert c.post("/api/demo", headers=h["vic"]).status_code == 403   # viewers cannot change anything
    d = c.post("/api/demo", headers=h["eve"]).json()
    pid, did = d["project"]["id"], d["drawings"]["A"]
    run = c.post(f"/api/projects/{pid}/drawings/{did}/calculate", headers=h["eve"], json={"label": "A"})
    assert run.status_code == 200, run.text
    return dict(pid=pid, did=did, run=run.json())


def test_roles_on_the_api(env, team, project):
    c, h, pid = env["client"], team["h"], project["pid"]
    for u in ("vic", "eve", "cal", "ann"):
        assert c.get(f"/api/projects/{pid}", headers=h[u]).status_code == 200
        assert c.get(f"/api/projects/{pid}/runs/{project['run']['id']}", headers=h[u]).status_code == 200
    r = c.put(f"/api/projects/{pid}/settings", headers=h["vic"], json={})
    assert r.status_code == 403 and "viewer" in r.json()["detail"]
    assert c.post("/api/projects", headers=h["vic"], json={"name": "No"}).status_code == 403
    other = c.post("/api/projects", headers=h["eve"], json={"name": "Spare"}).json()["id"]
    # deleting a project needs an approver
    assert c.delete(f"/api/projects/{other}", headers=h["eve"]).status_code == 403
    assert c.delete(f"/api/projects/{other}", headers=h["cal"]).status_code == 403
    assert c.delete(f"/api/projects/{other}", headers=h["ann"]).status_code == 200


def test_signing_steps_follow_roles_and_accounts(env, team, project):
    c, h, pid = env["client"], team["h"], project["pid"]
    url = f"/api/projects/{pid}/document/revisions"
    assert c.post(url, headers=h["vic"], json={"revision": "A", "run_id": project["run"]["id"]}).status_code == 403
    r = c.post(url, headers=h["eve"], json={"revision": "A", "run_id": project["run"]["id"]})
    assert r.status_code == 200, r.text
    sign = lambda u, step: c.post(f"{url}/A/sign", headers=h[u], json={"step": step, "name": "Someone Else"})  # noqa
    assert sign("vic", "prepare").status_code == 403
    r = sign("eve", "prepare")
    assert r.status_code == 200 and r.json()["prepared"]["name"] == "Eve Engineer"   # the account, not the typed name
    assert r.json()["prepared"]["user_id"] == team["users"]["eve"]["id"]
    assert sign("eve", "check").status_code == 403
    assert sign("cal", "approve").status_code == 403
    r = sign("cal", "check")
    assert r.status_code == 200 and r.json()["checked"]["name"] == "Cal Checker"
    r = sign("ann", "approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert r.json()["approved"]["user_id"] == team["users"]["ann"]["id"]


def test_same_account_cannot_prepare_and_check(env, team, project):
    c, h, pid = env["client"], team["h"], project["pid"]
    url = f"/api/projects/{pid}/document/revisions"
    assert c.post(url, headers=h["ann"], json={"revision": "B", "run_id": project["run"]["id"]}).status_code == 200
    assert c.post(f"{url}/B/sign", headers=h["ann"], json={"step": "prepare"}).status_code == 200
    r = c.post(f"{url}/B/sign", headers=h["ann"], json={"step": "check"})
    assert r.status_code == 409 and "different person" in r.json()["detail"]


def test_project_role_overrides_global_role(env, team, project):
    c, h, pid = env["client"], team["h"], project["pid"]
    spare = c.post("/api/projects", headers=h["eve"], json={"name": "Other"}).json()["id"]
    vic = team["users"]["vic"]["id"]
    assert c.put(f"/api/auth/projects/{pid}/members", headers=h["eve"],
                 json={"user_id": vic, "role": "engineer"}).status_code == 403
    r = c.put(f"/api/auth/projects/{pid}/members", headers=h["admin"], json={"user_id": vic, "role": "engineer"})
    assert r.status_code == 200 and r.json()[0]["role"] == "engineer"
    assert c.put(f"/api/projects/{pid}/document", headers=h["vic"], json={"document_title": "X"}).status_code == 200
    assert c.put(f"/api/projects/{spare}/document", headers=h["vic"], json={"document_title": "X"}).status_code == 403
    c.put(f"/api/auth/projects/{pid}/members", headers=h["admin"], json={"user_id": vic, "role": None})
    assert c.put(f"/api/projects/{pid}/document", headers=h["vic"], json={"document_title": "Y"}).status_code == 403


def test_per_user_audit_log(env, team, project):
    c, h, pid = env["client"], team["h"], project["pid"]
    eve = team["users"]["eve"]["id"]
    log = c.get(f"/api/auth/audit?user_id={eve}", headers=h["admin"]).json()
    changes = [e for e in log if e["action"] == "api.change"]
    assert changes and all(e["username"] == "eve" for e in changes)
    assert any(e["method"] == "POST" and e["path"].endswith("/calculate") and e["status"] == 200 for e in changes)
    denied = c.get(f"/api/auth/audit?user_id={team['users']['vic']['id']}", headers=h["admin"]).json()
    assert any(e["action"] == "api.denied" and e["status"] == 403 for e in denied)
    # the project's own audit trail names who did each step
    trail = c.get(f"/api/projects/{pid}/audit", headers=h["vic"]).json()
    signs = {e["action"]: e for e in trail if e["action"].startswith("document.")}
    assert signs["document.approve"]["user"] == "Ann Approver"
    assert signs["document.check"]["user_id"] == team["users"]["cal"]["id"]
    assert c.get("/api/auth/audit", headers=h["ann"]).status_code == 403


def test_cookie_sessions_need_the_header(env, team, project):
    from fastapi.testclient import TestClient

    c = TestClient(env["main"].app)
    r = c.post("/api/auth/login", json={"username": "eve", "password": PW["eve"]})
    assert "evaq_session" in r.cookies
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=strict" in sc
    assert c.get(f"/api/projects/{project['pid']}").status_code == 200
    body = {"document_title": "Cookie"}
    r = c.put(f"/api/projects/{project['pid']}/document", json=body)
    assert r.status_code == 403 and r.json()["code"] == "csrf"
    assert c.put(f"/api/projects/{project['pid']}/document", json=body, headers={"X-EVAQ": "1"}).status_code == 200
    assert c.post("/api/auth/logout", headers={"X-EVAQ": "1"}).status_code == 200
    assert c.get(f"/api/projects/{project['pid']}").status_code == 401


def test_logout_expiry_disable_and_last_admin(env, team):
    c = env["client"]
    h = _login(c, "cal")
    assert c.get("/api/auth/me", headers=h).status_code == 200
    assert c.post("/api/auth/logout", headers=h).status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401
    h = _login(c, "cal")
    from evaq import db
    from datetime import datetime, timedelta, timezone

    with env["main"].auth_svc.engine.begin() as conn:
        conn.execute(update(db.sessions).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    assert c.get("/api/auth/me", headers=h).status_code == 401
    adm = _login(c, "admin")
    h = _login(c, "cal")
    cal = team["users"]["cal"]["id"]
    assert c.patch(f"/api/auth/users/{cal}", headers=adm, json={"active": False}).status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401
    assert c.post("/api/auth/login", json={"username": "cal", "password": PW["cal"]}).status_code == 403
    c.patch(f"/api/auth/users/{cal}", headers=adm, json={"active": True})
    me = team["users"]["admin"]["id"]
    r = c.patch(f"/api/auth/users/{me}", headers=adm, json={"is_admin": False})
    assert r.status_code == 409


def test_password_change_signs_out_everywhere(env, team):
    c = env["client"]
    h = _login(c, "ann")
    r = c.post("/api/auth/password", headers=h, json={"old_password": "wrong-wrong", "new_password": "Brand-new-2026!"})
    assert r.status_code == 403
    r = c.post("/api/auth/password", headers=h, json={"old_password": PW["ann"], "new_password": "Brand-new-2026!"})
    assert r.status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401
    PW["ann"] = "Brand-new-2026!"
    _login(c, "ann")


def test_sso_seam_maps_registered_accounts_only(env, team):
    from evaq.auth.providers import Identity
    from evaq.auth.service import AuthError

    svc = env["main"].auth_svc
    svc.create_user("sso.user", "SSO User", "viewer", auth_provider="oidc:example-idp", external_subject="sub-123")
    token, user = svc.login_identity(Identity(provider="oidc:example-idp", subject="sub-123"))
    assert user["username"] == "sso.user" and svc.resolve(token)["id"] == user["id"]
    with pytest.raises(AuthError):
        svc.login_identity(Identity(provider="oidc:example-idp", subject="unknown"))
    with pytest.raises(AuthError):   # an SSO account has no EVAQ password
        svc.set_password(user["id"], "Something-long-1")
    r = env["client"].post("/api/auth/login", json={"username": "sso.user", "password": "anything-at-all"})
    assert r.status_code == 401


def test_schema_is_postgres_ready():
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateIndex, CreateTable

    from evaq import db

    for t in db.metadata.sorted_tables:
        for dialect in (postgresql.dialect(), sqlite.dialect()):
            assert "CREATE TABLE" in str(CreateTable(t).compile(dialect=dialect))
            for ix in t.indexes:
                str(CreateIndex(ix).compile(dialect=dialect))


def test_migrate_file_projects(tmp_path):
    """Projects made with the file store move into the database unchanged; files stay as the backup."""
    from fastapi.testclient import TestClient

    from evaq.auth.migrate import migrate_file_projects
    from evaq.db import get_engine
    from evaq.storage import DbRecords, FileRecords, Store, verify_run

    import evaq.main as main

    saved = {k: os.environ.get(k) for k in ("EVAQ_DATA_DIR", "EVAQ_AUTH", "EVAQ_RECORDS")}
    try:
        os.environ.update(EVAQ_DATA_DIR=str(tmp_path), EVAQ_RECORDS="file")
        os.environ.pop("EVAQ_AUTH", None)
        importlib.reload(main)
        c = TestClient(main.app)
        d = c.post("/api/demo").json()
        pid = d["project"]["id"]
        for rev in ("A", "B"):
            c.post(f"/api/projects/{pid}/drawings/{d['drawings'][rev]}/calculate", json={"label": rev})
        files_before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}

        eng = get_engine(data_dir=tmp_path)
        rep = migrate_file_projects(tmp_path, eng)
        assert rep["projects"] == 1 and rep["records"] == len(files_before)
        assert rep["runs_checked"] >= 2 and rep["runs_hash_mismatch"] == [] and rep["conflicts"] == []
        assert rep["audit_lines"] > 0
        again = migrate_file_projects(tmp_path, eng)
        assert again["records"] == 0 and again["skipped_same"] == len(files_before) and again["audit_lines"] == 0
        assert {p: p.read_bytes() for p in tmp_path.rglob("*.json")} == files_before

        fs, ds = Store(str(tmp_path), FileRecords(tmp_path)), Store(str(tmp_path), DbRecords(eng))
        assert [p.model_dump() for p in fs.list_projects()] == [p.model_dump() for p in ds.list_projects()]
        assert [x.model_dump() for x in fs.list_drawings(pid)] == [x.model_dump() for x in ds.list_drawings(pid)]
        assert fs.list_runs(pid) == ds.list_runs(pid)
        for r in fs.list_runs(pid):
            got = ds.get_run(pid, r["id"])
            assert got == json.loads(json.dumps(fs.get_run(pid, r["id"]), default=str)) and verify_run(got)
        trail = ds.read_audit(pid)
        assert trail[0]["action"] == "migration.import" and trail[1:] == fs.read_audit(pid)
        # the app runs on the migrated database and recalculates to the same times
        os.environ["EVAQ_RECORDS"] = "db"
        importlib.reload(main)
        c2 = TestClient(main.app)
        did = d["drawings"]["A"]
        old = fs.latest_run(pid, did)
        new = c2.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={"label": "after"}).json()
        assert [round(r.get("total_time_s") or 0, 3) for r in new["results"]] == \
               [round(r.get("total_time_s") or 0, 3) for r in old["results"]]
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(main)
