import datetime as dt

import app.db as db
import app.ops as ops
import app.scheduler as scheduler


# ---- schedule windows ----

def mkdt(wd, hour, minute=0):
    # 2024-01-01 is a Monday (weekday 0)
    return dt.datetime(2024, 1, 1 + wd, hour, minute)


def test_day_window():
    weekdays = [0, 1, 2, 3, 4]
    assert scheduler.in_window(mkdt(0, 10), weekdays, "09:00", "17:00")
    assert not scheduler.in_window(mkdt(0, 18), weekdays, "09:00", "17:00")
    assert not scheduler.in_window(mkdt(5, 10), weekdays, "09:00", "17:00")  # Saturday


def test_overnight_window():
    weekend = [4, 5, 6]  # Fri, Sat, Sun
    assert scheduler.in_window(mkdt(4, 23), weekend, "22:00", "07:00")     # Fri 23:00
    assert scheduler.in_window(mkdt(5, 6, 30), weekend, "22:00", "07:00")  # Sat 06:30
    assert not scheduler.in_window(mkdt(5, 8), weekend, "22:00", "07:00")  # Sat 08:00
    assert not scheduler.in_window(mkdt(0, 23), weekend, "22:00", "07:00")  # Monday 23:00


def test_zero_length_window():
    assert not scheduler.in_window(mkdt(0, 12), [0], "12:00", "12:00")


# ---- scheduler tick against a fake ops layer ----

def _reset():
    db.execute("DELETE FROM schedules")
    db.execute("DELETE FROM schedule_state")
    db.execute("DELETE FROM routers")


def test_tick_blocks_device_inside_window(monkeypatch):
    _reset()
    rid = db.add_router("r1", "192.168.1.1", "root", "pw")["id"]
    sid = db.add_schedule(rid, "bedtime", "device_mac", "AA:BB:CC:DD:EE:FF",
                          [0, 1, 2, 3, 4, 5, 6], "22:00", "07:00")["id"]

    calls = []
    monkeypatch.setattr(ops, "set_device_block",
                        lambda router, mac, blocked, name: calls.append((mac, blocked, name)))
    monkeypatch.setattr(scheduler, "ops", ops)

    scheduler.tick(dt.datetime(2024, 1, 1, 23, 0))  # Mon 23:00, inside overnight window
    assert calls == [("AA:BB:CC:DD:EE:FF", True, "bedtime")]
    assert db.get_schedule_state(sid) is True

    scheduler.tick(dt.datetime(2024, 1, 1, 23, 0, 30))  # still inside: no duplicate
    assert len(calls) == 1

    scheduler.tick(dt.datetime(2024, 1, 2, 8, 0))  # outside: unblock
    assert calls[-1] == ("AA:BB:CC:DD:EE:FF", False, "bedtime")
    assert db.get_schedule_state(sid) is False


def test_tick_wifi_iface_schedule(monkeypatch):
    _reset()
    rid = db.add_router("r2", "192.168.1.2", "root", "pw")["id"]
    db.add_schedule(rid, "kids-wifi", "wifi_iface", "default_radio1",
                    [0, 1, 2, 3, 4, 5, 6], "09:00", "17:00")

    calls = []
    monkeypatch.setattr(ops, "set_wifi_iface_enabled_silent",
                        lambda router, section, enabled: calls.append((section, enabled)))
    monkeypatch.setattr(scheduler, "ops", ops)

    scheduler.tick(dt.datetime(2024, 1, 1, 10, 0))  # inside -> disable
    assert calls == [("default_radio1", False)]
    scheduler.tick(dt.datetime(2024, 1, 1, 18, 0))  # outside -> re-enable
    assert calls[-1] == ("default_radio1", True)


def test_tick_disabled_schedule_is_ignored(monkeypatch):
    _reset()
    rid = db.add_router("r3", "192.168.1.3", "root", "pw")["id"]
    db.add_schedule(rid, "paused", "device_mac", "AA:BB:CC:00:00:01",
                    [0, 1, 2, 3, 4, 5, 6], "00:00", "23:59", enabled=False)

    calls = []
    monkeypatch.setattr(ops, "set_device_block",
                        lambda router, mac, blocked, name: calls.append(mac))
    monkeypatch.setattr(scheduler, "ops", ops)

    scheduler.tick(dt.datetime(2024, 1, 1, 12, 0))
    assert calls == []
