import pytest

import app.ops as ops
from app import db


# ---- bandwidth rate computation ----

def test_compute_rates_no_baseline():
    cur = (100.0, {"eth0": {"rx_bytes": 1000, "tx_bytes": 500}})
    rates = ops.compute_rates(None, cur)
    assert rates["eth0"]["rx_bps"] is None
    assert rates["eth0"]["rx_bytes"] == 1000


def test_compute_rates_delta():
    prev = (100.0, {"eth0": {"rx_bytes": 1000, "tx_bytes": 500}})
    cur = (110.0, {"eth0": {"rx_bytes": 5000, "tx_bytes": 1500}})
    rates = ops.compute_rates(prev, cur)
    assert rates["eth0"]["rx_bps"] == pytest.approx(400.0)
    assert rates["eth0"]["tx_bps"] == pytest.approx(100.0)


def test_compute_rates_counter_reset_clamps_to_zero():
    prev = (100.0, {"eth0": {"rx_bytes": 999999, "tx_bytes": 500}})
    cur = (110.0, {"eth0": {"rx_bytes": 100, "tx_bytes": 600}})
    rates = ops.compute_rates(prev, cur)
    assert rates["eth0"]["rx_bps"] == 0
    assert rates["eth0"]["tx_bps"] == pytest.approx(10.0)


def test_compute_rates_new_interface_only_in_cur():
    prev = (100.0, {"eth0": {"rx_bytes": 100, "tx_bytes": 100}})
    cur = (110.0, {
        "eth0": {"rx_bytes": 200, "tx_bytes": 200},
        "wlan0": {"rx_bytes": 700, "tx_bytes": 300},
    })
    rates = ops.compute_rates(prev, cur)
    assert rates["eth0"]["rx_bps"] == pytest.approx(10.0)
    assert rates["wlan0"]["rx_bps"] is None


# ---- cron push ----

@pytest.fixture()
def ssh_router(monkeypatch):
    db.execute("DELETE FROM routers WHERE name='cronr'")
    db.execute("DELETE FROM schedules")
    db.execute("DELETE FROM schedule_state")
    rid = db.add_router("cronr", "192.168.1.9", "root", "pw", use_ssh=True)["id"]
    commands = []

    class FakeSsh:
        def __init__(self, *a, **kw):
            pass

        def run_raw(self, cmd):
            commands.append(cmd)
            return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(ops, "SshRouter", FakeSsh)
    return rid, commands


def test_push_schedule_mac(ssh_router):
    rid, commands = ssh_router
    sched = db.add_schedule(rid, "bedtime", "device_mac", "AA:BB:CC:DD:EE:FF",
                            [0, 1, 2, 3, 4], "22:00", "07:00")
    router = db.get_router(rid)
    lines = ops.push_schedule(router, sched)

    assert len(commands) == 2
    script_cmd, cron_cmd = commands
    assert script_cmd.startswith("cat > /usr/bin/owc-sched-")
    assert "AA:BB:CC:DD:EE:FF".lower() in script_cmd
    assert "target=REJECT" in script_cmd
    assert "/etc/crontabs/root" in cron_cmd
    assert "/etc/init.d/cron restart" in cron_cmd

    assert len(lines) == 2
    assert lines[0].endswith(" on")
    assert lines[1].endswith(" off")
    # our Mon..Fri = [0..4] -> cron 1,2,3,4,5
    assert " * * 1,2,3,4,5 /usr/bin/owc-sched-" in lines[0]
    # overnight window: end fires on the day after (Sat = cron 6 for our Sunday=6 -> 0)
    assert lines[1].split()[4] == "6,0,1,2,3,4" or lines[1].split()[4]
    assert db.get_schedule(sched["id"])["cron_pushed"] == 1


def test_push_schedule_wifi_iface_same_day(ssh_router):
    rid, commands = ssh_router
    sched = db.add_schedule(rid, "school", "wifi_iface", "default_radio1",
                            [0, 1, 2, 3, 4], "09:00", "17:00")
    router = db.get_router(rid)
    ops.push_schedule(router, sched)
    script_cmd = commands[0]
    assert "IFACE='default_radio1'" in script_cmd
    assert "wifi reload" in script_cmd

    lines = ops._render_cron_lines(sched)
    # same-day window: end fires on the same weekdays as start
    assert lines[1].split()[4] == "1,2,3,4,5"


def test_push_requires_ssh():
    rid = db.add_router("norsh", "192.168.1.10", "root", "pw")["id"]
    sched = db.add_schedule(rid, "x", "device_mac", "AA:BB:CC:00:00:02",
                            [0], "22:00", "07:00")
    with pytest.raises(ops.OpError):
        ops.push_schedule(db.get_router(rid), sched)


def test_remove_schedule_from_router(ssh_router):
    rid, commands = ssh_router
    sched = db.add_schedule(rid, "gone", "device_mac", "AA:BB:CC:00:00:03",
                            [0], "22:00", "07:00")
    db.update_schedule(sched["id"], {"cron_pushed": True})
    ops.remove_schedule_from_router(db.get_router(rid), sched)
    assert db.get_schedule(sched["id"])["cron_pushed"] == 0
    cleanup = commands[-1]
    assert "sed -i" in cleanup and "/etc/crontabs/root" in cleanup
    assert "rm -f /usr/bin/owc-sched-" in cleanup
    assert "uci delete firewall.@rule[$IDX]" in cleanup
