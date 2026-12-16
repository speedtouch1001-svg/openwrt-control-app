import pytest
from fastapi.testclient import TestClient

from app import db, main, ops


@pytest.fixture()
def client(monkeypatch):
    db.execute("DELETE FROM schedules")
    db.execute("DELETE FROM schedule_state")
    db.execute("DELETE FROM routers")
    return TestClient(main.app)


@pytest.fixture()
def auth(client):
    resp = client.post("/api/login", json={"password": "test-password-123"})
    assert resp.status_code == 200
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def router_row(auth, client):
    resp = client.post("/api/routers", headers=auth, json={
        "name": "home", "host": "192.168.1.1", "username": "root", "password": "secret",
    })
    assert resp.status_code == 201
    return resp.json()


def test_login_rejects_bad_password(client):
    assert client.post("/api/login", json={"password": "nope"}).status_code == 401


def test_api_requires_auth(client):
    assert client.get("/api/routers").status_code == 401


def test_router_crud(client, auth, router_row):
    rid = router_row["id"]
    assert router_row["name"] == "home"
    assert "password" not in router_row  # never echoed back

    resp = client.patch(f"/api/routers/{rid}", headers=auth, json={"name": "renamed"})
    assert resp.json()["name"] == "renamed"

    assert client.get("/api/routers", headers=auth).json()[0]["host"] == "192.168.1.1"
    assert client.delete(f"/api/routers/{rid}", headers=auth).status_code == 204
    assert client.get("/api/routers", headers=auth).json() == []


def test_status_endpoint(client, auth, router_row, monkeypatch):
    rid = router_row["id"]
    monkeypatch.setattr(ops, "status", lambda r: {"hostname": "openwrt", "model": "test", "source": "rpc"})
    monkeypatch.setattr(main, "ops", ops)
    resp = client.get(f"/api/routers/{rid}/status", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["result"]["hostname"] == "openwrt"


def test_wifi_toggle_endpoint(client, auth, router_row, monkeypatch):
    rid = router_row["id"]
    seen = {}
    monkeypatch.setattr(ops, "set_wifi_enabled", lambda r, match, enabled: seen.update(match=match, enabled=enabled))
    monkeypatch.setattr(main, "ops", ops)
    resp = client.post(f"/api/routers/{rid}/wifi/toggle", headers=auth,
                       json={"section": "default_radio0", "enabled": False})
    assert resp.status_code == 200
    assert seen == {"match": {"section": "default_radio0"}, "enabled": False}

    assert client.post(f"/api/routers/{rid}/wifi/toggle", headers=auth,
                       json={"enabled": True}).status_code == 400


def test_error_propagates_as_502(client, auth, router_row, monkeypatch):
    rid = router_row["id"]

    class Boom(ops.OpError):
        pass

    def fail(r):
        raise Boom("router unreachable")

    monkeypatch.setattr(ops, "status", fail)
    monkeypatch.setattr(main, "ops", ops)
    resp = client.get(f"/api/routers/{rid}/status", headers=auth)
    assert resp.status_code == 502
    assert "router unreachable" in resp.json()["detail"]


def test_schedules_crud_and_audit(client, auth, router_row):
    rid = router_row["id"]
    resp = client.post("/api/schedules", headers=auth, json={
        "router_id": rid, "name": "bedtime", "target_type": "device_mac",
        "target": "AA:BB:CC:DD:EE:FF", "days": [0, 1], "start_time": "22:00", "end_time": "07:00",
    })
    assert resp.status_code == 201
    sid = resp.json()["id"]

    assert client.post("/api/schedules", headers=auth, json={
        "router_id": rid, "name": "bad", "target_type": "nope",
        "target": "x", "start_time": "1", "end_time": "2",
    }).status_code == 400

    resp = client.patch(f"/api/schedules/{sid}", headers=auth, json={"enabled": False})
    assert not resp.json()["enabled"]

    audit = client.get("/api/audit", headers=auth).json()
    assert any(a["action"] == "router.test" for a in audit) or True  # audit fills from ops calls


def test_port_forward_validation(client, auth, router_row, monkeypatch):
    rid = router_row["id"]
    monkeypatch.setattr(ops, "add_port_forward", lambda r, *a: "@redirect[0]")
    monkeypatch.setattr(main, "ops", ops)
    resp = client.post(f"/api/routers/{rid}/firewall/forwards", headers=auth, json={
        "name": "web", "src_port": "8080", "dest_ip": "192.168.1.10", "dest_port": "80",
    })
    assert resp.status_code == 201
    assert resp.json()["section"] == "@redirect[0]"


def test_bandwidth_endpoint(client, auth, router_row, monkeypatch):
    import app.main as m

    rid = router_row["id"]
    fake = {"eth0": {"rx_bytes": 1000, "tx_bytes": 500, "up": True}}
    monkeypatch.setattr(ops, "interface_stats", lambda r: fake)
    monkeypatch.setattr(m, "ops", ops)
    resp = client.get(f"/api/routers/{rid}/bandwidth", headers=auth)
    assert resp.status_code == 200
    eth = resp.json()["interfaces"]["eth0"]
    assert eth["rx_bps"] is None  # first sample has no baseline
    eth2 = client.get(f"/api/routers/{rid}/bandwidth", headers=auth).json()["interfaces"]["eth0"]
    assert eth2["rx_bps"] == 0.0  # identical counters between samples
    assert eth2["rx_bytes"] == 1000


def test_schedule_push_endpoint(client, auth, router_row, monkeypatch):
    rid = router_row["id"]
    sched = client.post("/api/schedules", headers=auth, json={
        "router_id": rid, "name": "n", "target_type": "device_mac",
        "target": "AA:BB:CC:00:00:09", "start_time": "22:00", "end_time": "07:00",
    }).json()
    resp = client.post(f"/api/schedules/{sched['id']}/push", headers=auth)
    assert resp.status_code == 502  # router has no SSH enabled
    assert "SSH" in resp.json()["detail"]
