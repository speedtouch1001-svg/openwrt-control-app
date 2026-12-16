"""SQLite storage for routers, schedules and the audit log.

Router credentials are stored in this local database. Protect the file: run
the app on a trusted host, keep the DB out of version control, and restrict
permissions (the app creates it with 0600).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

DB_PATH = os.environ.get("OPENWRT_CONTROL_DB", os.path.join(os.path.dirname(__file__), "..", "data", "control.db"))

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS routers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    host TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT 'root',
    password TEXT NOT NULL DEFAULT '',
    use_https INTEGER NOT NULL DEFAULT 0,
    rpc_port INTEGER,
    ssh_port INTEGER,
    use_ssh INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    router_id INTEGER NOT NULL REFERENCES routers(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('wifi_iface', 'device_mac')),
    target TEXT NOT NULL,
    days TEXT NOT NULL DEFAULT '[0,1,2,3,4,5,6]',
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS schedule_state (
    schedule_id INTEGER PRIMARY KEY REFERENCES schedules(id) ON DELETE CASCADE,
    applied INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    router_id INTEGER,
    router_name TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    result TEXT NOT NULL DEFAULT 'ok'
);
"""


def get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        try:
            _conn.execute("ALTER TABLE schedules ADD COLUMN cron_pushed INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        _conn.commit()
        try:
            os.chmod(DB_PATH, 0o600)
        except OSError:
            pass
    return _conn


def query(sql: str, params: tuple = ()) -> list[dict]:
    with _lock:
        cur = get_conn().execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
    return rows


def execute(sql: str, params: tuple = ()) -> int:
    with _lock:
        conn = get_conn()
        cur = conn.execute(sql, params)
        conn.commit()
        lastid = cur.lastrowid
        cur.close()
    return lastid or 0


# ---- routers ----

def add_router(name: str, host: str, username: str, password: str,
               use_https: bool = False, rpc_port: int | None = None,
               ssh_port: int | None = None, use_ssh: bool = False) -> dict:
    rid = execute(
        "INSERT INTO routers (name, host, username, password, use_https, rpc_port, ssh_port, use_ssh, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (name, host, username, password, int(use_https), rpc_port, ssh_port, int(use_ssh), time.time()),
    )
    return get_router(rid)


def get_router(router_id: int) -> dict | None:
    rows = query("SELECT * FROM routers WHERE id=?", (router_id,))
    return rows[0] if rows else None


def list_routers() -> list[dict]:
    return query("SELECT * FROM routers ORDER BY id")


def update_router(router_id: int, fields: dict) -> None:
    allowed = ("name", "host", "username", "password", "use_https", "rpc_port", "ssh_port", "use_ssh")
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed and value is not None:
            sets.append(f"{key}=?")
            params.append(int(value) if isinstance(value, bool) else value)
    if not sets:
        return
    params.append(router_id)
    execute(f"UPDATE routers SET {', '.join(sets)} WHERE id=?", tuple(params))


def delete_router(router_id: int) -> None:
    execute("DELETE FROM routers WHERE id=?", (router_id,))


# ---- schedules ----

def add_schedule(router_id: int, name: str, target_type: str, target: str,
                 days: list[int], start_time: str, end_time: str, enabled: bool = True) -> dict:
    sid = execute(
        "INSERT INTO schedules (router_id, name, target_type, target, days, start_time, end_time, enabled, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (router_id, name, target_type, target, json.dumps(days), start_time, end_time, int(enabled), time.time()),
    )
    return get_schedule(sid)


def get_schedule(schedule_id: int) -> dict | None:
    rows = query("SELECT * FROM schedules WHERE id=?", (schedule_id,))
    row = rows[0] if rows else None
    if row:
        row["days"] = json.loads(row["days"])
    return row


def list_schedules(router_id: int | None = None) -> list[dict]:
    if router_id is None:
        rows = query("SELECT * FROM schedules ORDER BY id")
    else:
        rows = query("SELECT * FROM schedules WHERE router_id=? ORDER BY id", (router_id,))
    for row in rows:
        row["days"] = json.loads(row["days"])
    return rows


def update_schedule(schedule_id: int, fields: dict) -> None:
    allowed = ("name", "target_type", "target", "days", "start_time", "end_time", "enabled", "cron_pushed")
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed and value is not None:
            sets.append(f"{key}=?")
            params.append(json.dumps(value) if key == "days" else (int(value) if isinstance(value, bool) else value))
    if not sets:
        return
    params.append(schedule_id)
    execute(f"UPDATE schedules SET {', '.join(sets)} WHERE id=?", tuple(params))


def delete_schedule(schedule_id: int) -> None:
    execute("DELETE FROM schedules WHERE id=?", (schedule_id,))


def get_schedule_state(schedule_id: int) -> bool:
    rows = query("SELECT applied FROM schedule_state WHERE schedule_id=?", (schedule_id,))
    return bool(rows[0]["applied"]) if rows else False


def set_schedule_state(schedule_id: int, applied: bool) -> None:
    execute(
        "INSERT INTO schedule_state (schedule_id, applied, updated_at) VALUES (?,?,?)"
        " ON CONFLICT(schedule_id) DO UPDATE SET applied=excluded.applied, updated_at=excluded.updated_at",
        (schedule_id, int(applied), time.time()),
    )


# ---- audit log ----

def audit(router_id: int | None, router_name: str | None, action: str, detail: str, result: str = "ok") -> None:
    execute(
        "INSERT INTO audit_log (ts, router_id, router_name, action, detail, result) VALUES (?,?,?,?,?,?)",
        (time.time(), router_id, router_name, action, detail, result),
    )


def list_audit(limit: int = 200) -> list[dict]:
    return query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
