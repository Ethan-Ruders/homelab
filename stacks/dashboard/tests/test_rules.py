"""Règles de sécurité des boutons du tableau de bord (cahier des charges, « À ne surtout pas faire »).

Lancement : docker run --rm -e DATA_DIR=/tmp homelab-dashboard:local sh -c "pip install -q pytest && python -m pytest -q tests"
Les tests n'appellent aucun service : l'état est simulé, et le serveur ne démarre pas sa boucle de lecture.
"""
import os
import sys
import tempfile

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SERVICES = {"groups": [{"name": "Test", "services": [
    {"name": "Metabase", "container": "metabase", "on_demand": True},
    {"name": "Nextcloud", "container": "nextcloud"},
    {"name": "Authelia", "container": "authelia"},
    {"name": "Nginx Proxy Manager", "container": "nginx-proxy-manager"},
    {"name": "AdGuard Home", "container": "adguard-home"},
    {"name": "Tableau", "container": "homelab-dashboard"},
    {"name": "Proxmox VE", "url": "https://proxmox.homelab"},
]}], "disks": []}


@pytest.fixture(autouse=True)
def fake_state(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "load_config", lambda: SERVICES)
    monkeypatch.setattr(main, "HOST_REQUESTS", tmp_path)
    main._rate.clear()
    main.state["sources"]["docker"] = {"ok": True}
    main.state["docker"] = {n: {"state": "running", "status": "Up 2 hours"} for n in
                            ("nextcloud", "authelia", "nginx-proxy-manager", "adguard-home", "homelab-dashboard")}
    main.state["arcane"] = {"containers": {n: {"id": n + "-id", "update": True, "image": n} for n in
                                           ("nextcloud", "authelia", "metabase", "nginx-proxy-manager")}}
    main.state["host"] = {"rollback": {"authelia": {}, "nextcloud": {}}, "jobs": {}}
    yield


client = TestClient(main.app)  # sans « with » : la boucle de lecture ne démarre pas


def post(action, target, confirm=True, **headers):
    return client.post("/api/actions", json={"action": action, "target": target, "confirm": confirm},
                       headers={"Remote-User": "test", **headers})


@pytest.mark.parametrize("svc", ["authelia", "nginx-proxy-manager", "adguard-home", "tableau"])
@pytest.mark.parametrize("action", ["restart", "stop", "start", "update", "rollback"])
def test_protected_services_never_get_actions(svc, action):
    assert post(action, svc).status_code == 403


def test_protected_services_offer_no_button():
    for svc in SERVICES["groups"][0]["services"]:
        if svc.get("container") in main.PROTECTED:
            assert main.allowed_actions(svc, "ok") == []


def test_confirmation_is_mandatory():
    assert post("restart", "nextcloud", confirm=False).status_code == 400
    assert post("restart", "nextcloud", confirm="yes").status_code == 400


def test_unknown_action_and_target_are_refused():
    assert post("delete", "nextcloud").status_code == 400
    assert post("prune", "").status_code == 400
    assert post("restart", "../etc/passwd").status_code == 404
    assert post("snapshot", "999").status_code == 404


def test_no_vm_shutdown_exists():
    for action in ("shutdown", "stop-vm", "reboot", "destroy"):
        assert post(action, "101").status_code == 400


def test_cross_origin_post_is_refused():
    r = post("restart", "nextcloud", Origin="https://evil.example", Host="home.homelab.lan")
    assert r.status_code == 403


def test_links_without_container_have_no_actions():
    assert main.allowed_actions({"name": "Proxmox VE"}, "link") == []


def test_on_demand_service_can_be_started_and_stopped():
    svc = SERVICES["groups"][0]["services"][0]
    assert "start" in main.allowed_actions(svc, "off")
    assert "stop" in main.allowed_actions(svc, "ok")


def test_maintenance_only_accepts_known_durations(tmp_path):
    assert post("maintenance", "99h").status_code == 400
    assert post("maintenance", "1h").status_code == 200
    assert (main.HOST_REQUESTS / "maintenance-1h").exists()


def test_rollback_request_names_the_container_not_user_input():
    assert post("rollback", "nextcloud").status_code == 200
    assert (main.HOST_REQUESTS / "rollback--nextcloud").exists()


def test_rate_limit():
    codes = [post("maintenance", "off").status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and 429 in codes[10:]


def test_security_headers():
    r = client.get("/healthz")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_no_secret_in_state(monkeypatch):
    monkeypatch.setattr(main, "ARCANE_KEY", "arc_secret_value")
    monkeypatch.setattr(main, "PVE_TOKEN", "dashboard@pve!dash=pve_secret_value")
    body = client.get("/api/state").text
    assert "arc_secret_value" not in body and "pve_secret_value" not in body


def test_auto_update_skips_protected(monkeypatch):
    """Les mises à jour automatiques suivent les mêmes règles : jamais un service protégé."""
    started = {}
    monkeypatch.setattr(main.asyncio, "create_task", lambda coro: (started.setdefault("todo", coro.cr_frame.f_locals["todo"]), coro.close()))
    main.state["bulk"] = None
    main.start_bulk("automatique", auto=True)
    names = {s["container"] for s in started.get("todo", [])}
    assert "nextcloud" in names  # noms de conteneurs
    assert not names & main.PROTECTED


def test_auto_update_skips_stopped_on_demand(monkeypatch):
    """Un service à la demande arrêté n'est pas réveillé par la mise à jour de la nuit (bug Metabase du 18/12)."""
    started = {}
    monkeypatch.setattr(main.asyncio, "create_task", lambda coro: (started.setdefault("todo", coro.cr_frame.f_locals["todo"]), coro.close()))
    main.state["bulk"] = None
    main.start_bulk("automatique", auto=True)
    names = {s["container"] for s in started.get("todo", [])}
    assert "metabase" not in names
    main.state["docker"]["metabase"] = {"state": "running", "status": "Up 5 minutes"}
    main.state["bulk"] = None
    started.clear()
    main.start_bulk("automatique", auto=True)
    assert "metabase" in {s["container"] for s in started.get("todo", [])}


def _run_wait(monkeypatch, statuses, health=None, **kw):
    """Joue wait_healthy sur une suite d'états Docker simulés (un par tour)."""
    import asyncio
    seq = iter(statuses)
    clock = {"t": 0.0}

    async def fake_sleep(s):
        clock["t"] += s

    async def fake_fetch(_c):
        st = next(seq, statuses[-1])
        return {"nextcloud": {"state": "running" if st else "exited", "status": st or "Exited (139)"}}

    async def fake_run_source(name, coro):
        main.state["docker"] = await coro

    monkeypatch.setattr(main.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(main, "_clock", lambda: clock["t"])
    monkeypatch.setattr(main, "fetch_docker", fake_fetch)
    monkeypatch.setattr(main, "run_source", fake_run_source)
    svc = {"name": "Nextcloud", "container": "nextcloud"}
    if health is not None:
        svc["health"] = "http://x/health"

        async def fake_probe(_c, _s):
            return health
        monkeypatch.setattr(main, "probe_health", fake_probe)
    return asyncio.run(main.wait_healthy(None, svc, **kw))


def test_wait_healthy_needs_stability(monkeypatch):
    assert _run_wait(monkeypatch, ["Up 5 seconds"] * 100, timeout=300, stable=90)
    # en ligne 60 s puis plantage (cas Metabase) : échec
    assert not _run_wait(monkeypatch, ["Up 5 seconds"] * 12 + [None], timeout=300, stable=90)
    # jamais revenu : échec à l'expiration
    assert not _run_wait(monkeypatch, [None], timeout=60, stable=30)
    # santé Docker en démarrage puis healthy : réussite
    assert _run_wait(monkeypatch, ["Up 5 seconds (health: starting)"] * 6 + ["Up 1 minute (healthy)"], timeout=300, stable=30)
    # en ligne mais l'adresse de santé ne répond pas : échec
    assert not _run_wait(monkeypatch, ["Up 5 seconds"], health=False, timeout=60, stable=30)


def test_bulk_update_continues_after_failure(monkeypatch):
    """Un échec n'arrête plus la série : les services suivants sont mis à jour, l'échec est signalé."""
    import asyncio

    class R:
        status_code = 200

    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, *a, **k): return R()

    results = {"nextcloud": False, "metabase": True}

    async def fake_wait(_c, svc, **_k):
        return results[svc["container"]]

    async def noop(*a, **k):
        return {}

    rolled = []

    async def fake_rollback(svc):
        rolled.append(svc["container"])

    monkeypatch.setattr(main.httpx, "AsyncClient", C)
    monkeypatch.setattr(main, "wait_healthy", fake_wait)
    monkeypatch.setattr(main, "run_source", noop)
    monkeypatch.setattr(main, "fetch_arcane", noop)
    monkeypatch.setattr(main, "rollback_later", fake_rollback)
    monkeypatch.setattr(main, "journal", lambda *a, **k: None)
    todo = [{"name": "Nextcloud", "container": "nextcloud"}, {"name": "Metabase", "container": "metabase"}]
    main.state["bulk"] = {"running": True, "total": 2, "done": [], "current": None, "failed": None,
                          "failed_list": [], "started": 0, "auto": True}

    async def go():
        await main.bulk_update(todo, "automatique", auto=True)
        await asyncio.sleep(0)
    asyncio.run(go())
    b = main.state["bulk"]
    assert b["done"] == ["Metabase"]
    assert b["failed"] == "Nextcloud"
    assert rolled == ["nextcloud"]
