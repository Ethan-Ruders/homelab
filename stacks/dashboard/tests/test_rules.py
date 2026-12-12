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
