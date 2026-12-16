"""FastAPI application: REST API + static dashboard."""
from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import time
import warnings
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, ops, scheduler
from .rpc import RpcError
from .ssh_client import SshError

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

APP_PASSWORD = os.environ.get("OPENWRT_CONTROL_PASSWORD", "")
_tokens: set[str] = set()

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.get_conn()
    task = asyncio.create_task(scheduler.run_forever())
    yield
    task.cancel()


app = FastAPI(title="OpenWrt Control", version="0.1.0", lifespan=lifespan)


# ---- auth (optional; only when OPENWRT_CONTROL_PASSWORD is set) ----

def require_auth(request: Request) -> None:
    if not APP_PASSWORD:
        return
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if any(hmac.compare_digest(token, t) for t in _tokens):
        return
    raise HTTPException(status_code=401, detail="unauthorized")


class LoginBody(BaseModel):
    password: str


@app.post("/api/login")
def login(body: LoginBody):
    if APP_PASSWORD and hmac.compare_digest(body.password, APP_PASSWORD):
        token = secrets.token_urlsafe(32)
        _tokens.add(token)
        return {"token": token}
    raise HTTPException(status_code=401, detail="bad password")


# ---- models ----

class RouterBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    host: str = Field(min_length=1, max_length=255)
    username: str = "root"
    password: str = ""
    use_https: bool = False
    rpc_port: int | None = None
    ssh_port: int | None = None
    use_ssh: bool = False


class RouterPatch(BaseModel):
    name: str | None = None
    host: str | None = None
    username: str | None = None
    password: str | None = None
    use_https: bool | None = None
    rpc_port: int | None = None
    ssh_port: int | None = None
    use_ssh: bool | None = None


class WifiToggleBody(BaseModel):
    section: str | None = None
    ssid: str | None = None
    device: str | None = None
    enabled: bool


class PortForwardBody(BaseModel):
    name: str
    proto: str = "tcp udp"
    src_zone: str = "wan"
    src_port: str
    dest_ip: str
    dest_port: str


class SshBody(BaseModel):
    command: str


class ScheduleBody(BaseModel):
    router_id: int
    name: str
    target_type: str
    target: str
    days: list[int] = list(range(7))
    start_time: str
    end_time: str
    enabled: bool = True


class SchedulePatch(BaseModel):
    name: str | None = None
    target_type: str | None = None
    target: str | None = None
    days: list[int] | None = None
    start_time: str | None = None
    end_time: str | None = None
    enabled: bool | None = None


# ---- routers ----

@app.get("/api/routers", dependencies=[Depends(require_auth)])
def get_routers():
    return [
        {k: v for k, v in r.items() if k != "password"}
        for r in db.list_routers()
    ]


@app.post("/api/routers", status_code=201, dependencies=[Depends(require_auth)])
def create_router(body: RouterBody):
    try:
        router = db.add_router(**body.model_dump())
    except Exception as exc:
        raise HTTPException(400, f"could not add router: {exc}") from exc
    return {k: v for k, v in router.items() if k != "password"}


@app.get("/api/routers/{router_id}", dependencies=[Depends(require_auth)])
def get_router(router_id: int):
    router = db.get_router(router_id)
    if not router:
        raise HTTPException(404, "router not found")
    return {k: v for k, v in router.items() if k != "password"}


@app.patch("/api/routers/{router_id}", dependencies=[Depends(require_auth)])
def patch_router(router_id: int, body: RouterPatch):
    if not db.get_router(router_id):
        raise HTTPException(404, "router not found")
    db.update_router(router_id, body.model_dump(exclude_none=True))
    return {k: v for k, v in db.get_router(router_id).items() if k != "password"}


@app.delete("/api/routers/{router_id}", status_code=204, dependencies=[Depends(require_auth)])
def remove_router(router_id: int):
    router = db.get_router(router_id)
    if not router:
        raise HTTPException(404, "router not found")
    db.delete_router(router_id)


@app.post("/api/routers/{router_id}/test", dependencies=[Depends(require_auth)])
def test_router(router_id: int):
    router = _router(router_id)
    try:
        info = ops.status(router)
        db.audit(router_id, router["name"], "router.test", f"ok via {info.get('source')}")
        return {"ok": True, "info": info}
    except (ops.OpError, RpcError, SshError) as exc:
        db.audit(router_id, router["name"], "router.test", str(exc), result="error")
        raise HTTPException(502, str(exc)) from exc


# ---- live data & control ----

def _router(router_id: int) -> dict:
    router = db.get_router(router_id)
    if not router:
        raise HTTPException(404, "router not found")
    return router


def _guard(router_id: int, fn, *args):
    router = _router(router_id)
    try:
        result = fn(router, *args)
        return {"ok": True, "result": result}
    except (ops.OpError, RpcError, SshError) as exc:
        db.audit(router_id, router["name"], getattr(fn, "__name__", "op"), str(exc), result="error")
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/routers/{router_id}/status", dependencies=[Depends(require_auth)])
def router_status(router_id: int):
    return _guard(router_id, ops.status)


@app.get("/api/routers/{router_id}/devices", dependencies=[Depends(require_auth)])
def router_devices(router_id: int):
    return _guard(router_id, ops.devices)


@app.get("/api/routers/{router_id}/wifi", dependencies=[Depends(require_auth)])
def router_wifi(router_id: int):
    return _guard(router_id, ops.list_wifi)


@app.post("/api/routers/{router_id}/wifi/toggle", dependencies=[Depends(require_auth)])
def router_wifi_toggle(router_id: int, body: WifiToggleBody):
    match = {k: v for k, v in body.model_dump().items() if k != "enabled" and v}
    if not match:
        raise HTTPException(400, "provide section, ssid or device")
    return _guard(router_id, ops.set_wifi_enabled, match, body.enabled)


@app.post("/api/routers/{router_id}/reboot", dependencies=[Depends(require_auth)])
def router_reboot(router_id: int):
    return _guard(router_id, ops.reboot)


@app.get("/api/routers/{router_id}/firewall", dependencies=[Depends(require_auth)])
def router_firewall(router_id: int):
    return _guard(router_id, ops.list_firewall)


@app.post("/api/routers/{router_id}/firewall/forwards", status_code=201, dependencies=[Depends(require_auth)])
def add_forward(router_id: int, body: PortForwardBody):
    router = _router(router_id)
    try:
        section = ops.add_port_forward(
            router, body.name, body.proto, body.src_zone,
            body.src_port, body.dest_ip, body.dest_port,
        )
    except (ops.OpError, RpcError, SshError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True, "section": section}


@app.delete("/api/routers/{router_id}/firewall/{config}/{section}", dependencies=[Depends(require_auth)])
def delete_fw_section(router_id: int, config: str, section: str):
    return _guard(router_id, ops.delete_firewall_section, section, config)


@app.post("/api/routers/{router_id}/ssh", dependencies=[Depends(require_auth)])
def run_ssh(router_id: int, body: SshBody):
    router = _router(router_id)
    try:
        return ops.run_ssh(router, body.command)
    except SshError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


# ---- schedules ----

@app.get("/api/schedules", dependencies=[Depends(require_auth)])
def get_schedules(router_id: int | None = None):
    return db.list_schedules(router_id)


@app.post("/api/schedules", status_code=201, dependencies=[Depends(require_auth)])
def create_schedule(body: ScheduleBody):
    if body.target_type not in ("wifi_iface", "device_mac"):
        raise HTTPException(400, "target_type must be wifi_iface or device_mac")
    if not _router(body.router_id):
        raise HTTPException(404, "router not found")
    try:
        return db.add_schedule(**body.model_dump())
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.patch("/api/schedules/{schedule_id}", dependencies=[Depends(require_auth)])
def patch_schedule(schedule_id: int, body: SchedulePatch):
    if not db.get_schedule(schedule_id):
        raise HTTPException(404, "schedule not found")
    db.update_schedule(schedule_id, body.model_dump(exclude_none=True))
    return db.get_schedule(schedule_id)


@app.delete("/api/schedules/{schedule_id}", status_code=204, dependencies=[Depends(require_auth)])
def remove_schedule(schedule_id: int):
    schedule = db.get_schedule(schedule_id)
    if not schedule:
        raise HTTPException(404, "schedule not found")
    if schedule.get("cron_pushed"):
        router = db.get_router(schedule["router_id"])
        if router:
            try:
                ops.remove_schedule_from_router(router, schedule)
            except (ops.OpError, SshError) as exc:
                db.delete_schedule(schedule_id)
                raise HTTPException(502, f"schedule deleted locally, but router cleanup failed: {exc}") from exc
    db.delete_schedule(schedule_id)


@app.post("/api/schedules/{schedule_id}/push", dependencies=[Depends(require_auth)])
def push_schedule(schedule_id: int):
    schedule = db.get_schedule(schedule_id)
    if not schedule:
        raise HTTPException(404, "schedule not found")
    router = _router(schedule["router_id"])
    try:
        lines = ops.push_schedule(router, schedule)
    except (ops.OpError, RpcError, SshError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True, "cron_lines": lines}


@app.post("/api/schedules/{schedule_id}/unpush", dependencies=[Depends(require_auth)])
def unpush_schedule(schedule_id: int):
    schedule = db.get_schedule(schedule_id)
    if not schedule:
        raise HTTPException(404, "schedule not found")
    router = _router(schedule["router_id"])
    try:
        ops.remove_schedule_from_router(router, schedule)
    except (ops.OpError, RpcError, SshError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True}


# ---- bandwidth ----

_bw_last: dict[int, tuple] = {}


@app.get("/api/routers/{router_id}/bandwidth", dependencies=[Depends(require_auth)])
def router_bandwidth(router_id: int):
    router = _router(router_id)
    now = time.time()
    try:
        stats = ops.interface_stats(router)
    except (ops.OpError, RpcError, SshError) as exc:
        raise HTTPException(502, str(exc)) from exc
    cur = (now, stats)
    rates = ops.compute_rates(_bw_last.get(router_id), cur)
    _bw_last[router_id] = cur
    return {"interfaces": rates}


# ---- audit ----

@app.get("/api/audit", dependencies=[Depends(require_auth)])
def get_audit(limit: int = 200):
    return db.list_audit(min(limit, 1000))


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
