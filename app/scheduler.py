"""Background scheduler for parental-control schedules.

Every tick it checks each enabled schedule: if "now" is inside the schedule's
window it enforces the block (device blocked via firewall rule, or WiFi
interface disabled); outside the window it clears it. State is tracked so we
only touch the router on transitions.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging

from . import db, ops

log = logging.getLogger(__name__)

TICK_SECONDS = 30


def in_window(now: dt.datetime, days: list[int], start: str, end: str) -> bool:
    """True if `now` falls in the weekly window. Supports overnight windows
    (e.g. start 22:00 end 07:00 spans midnight, attributed to the start day)."""
    start_t = dt.time.fromisoformat(start)
    end_t = dt.time.fromisoformat(end)
    weekday = now.weekday()  # Monday=0
    days_set = set(days)
    if start_t < end_t:
        return weekday in days_set and start_t <= now.time() < end_t
    if start_t > end_t:
        yesterday = (now - dt.timedelta(days=1)).weekday()
        return (weekday in days_set and now.time() >= start_t) or (
            yesterday in days_set and now.time() < end_t
        )
    return False  # zero-length window


def desired_state(schedule: dict, now: dt.datetime) -> bool:
    return in_window(now, schedule["days"], schedule["start_time"], schedule["end_time"])


def apply_schedule(schedule: dict, now: dt.datetime) -> None:
    want = desired_state(schedule, now)
    applied = db.get_schedule_state(schedule["id"])
    if want == applied:
        return
    router = db.get_router(schedule["router_id"])
    if router is None:
        return
    try:
        if schedule["target_type"] == "device_mac":
            ops.set_device_block(router, schedule["target"], want, schedule["name"])
        else:  # wifi_iface
            ops.set_wifi_iface_enabled_silent(router, schedule["target"], enabled=not want)
        db.set_schedule_state(schedule["id"], want)
        db.audit(router["id"], router["name"], "schedule.apply",
                 f"{schedule['name']} -> {'active' if want else 'inactive'}")
        log.info("schedule %s -> %s", schedule["name"], want)
    except (ops.OpError, ops.RpcError, ops.SshError) as exc:
        log.warning("schedule %s apply failed: %s", schedule["name"], exc)
        db.audit(router["id"], router["name"], "schedule.apply",
                 f"{schedule['name']} failed: {exc}", result="error")


def tick(now: dt.datetime | None = None) -> None:
    now = now or dt.datetime.now()
    for schedule in db.list_schedules():
        if not schedule["enabled"]:
            continue
        apply_schedule(schedule, now)


async def run_forever() -> None:
    log.info("scheduler started (tick every %ss)", TICK_SECONDS)
    while True:
        try:
            tick()
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)
