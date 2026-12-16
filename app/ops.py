"""Router operations facade: one place that knows how to do each action,
preferring LuCI RPC and falling back to SSH when the router is configured for it.
"""
from __future__ import annotations

import re

from . import db
from .rpc import LuciRpc, RpcError
from .ssh_client import SshRouter, SshError, validate_command


class OpError(Exception):
    pass


def _rpc_for(router: dict) -> LuciRpc:
    return LuciRpc(
        router["host"],
        username=router["username"],
        password=router["password"] or "",
        port=router["rpc_port"],
        use_https=bool(router["use_https"]),
    )


def _ssh_for(router: dict) -> SshRouter:
    return SshRouter(
        router["host"],
        username=router["username"],
        password=router["password"] or "",
        port=router["ssh_port"] or 22,
    )


def _run(router: dict, rpc_fn, ssh_cmd: str | None = None):
    """Try RPC; if the router is marked use_ssh (or RPC is unavailable) run the
    equivalent SSH command."""
    if not router.get("use_ssh"):
        try:
            with _rpc_for(router) as rpc:
                return rpc_fn(rpc)
        except RpcError:
            if ssh_cmd is None:
                raise
    if ssh_cmd is None:
        raise OpError("operation requires SSH but none is configured")
    result = _ssh_for(router).run(ssh_cmd)
    if result["exit_code"] != 0:
        raise OpError(f"ssh command failed: {result['stderr'].strip() or result['stdout'].strip()}")
    return result["stdout"]


# ---- status & devices ----

def status(router: dict) -> dict:
    try:
        with _rpc_for(router) as rpc:
            board = rpc.board_info()
            info = rpc.system_info()
            return {
                "hostname": board.get("hostname"),
                "model": board.get("model"),
                "firmware": board.get("release", {}).get("description"),
                "kernel": board.get("kernel"),
                "uptime_s": info.get("uptime"),
                "load": [info.get("load", [0, 0, 0])[i] / 65536.0 for i in range(3)],
                "memory": {
                    "total": info.get("memory", {}).get("total"),
                    "free": info.get("memory", {}).get("free"),
                },
                "source": "rpc",
            }
    except RpcError as exc:
        if not router.get("use_ssh"):
            raise OpError(str(exc)) from exc
        out = _ssh_for(router).run("uname -a; uptime; cat /proc/loadavg")
        if out["exit_code"] != 0:
            raise OpError(out["stderr"]) from exc
        return {"raw": out["stdout"].strip(), "source": "ssh"}


def devices(router: dict) -> dict:
    """Connected clients: DHCP leases + WiFi associations, merged by MAC."""

    def collect(rpc: LuciRpc) -> dict:
        leases = rpc.dhcp_leases()
        dhcp = [
            {
                "hostname": l.get("hostname") or "",
                "ip": l.get("ipaddr"),
                "mac": (l.get("macaddr") or "").lower(),
                "expires_s": l.get("expires"),
            }
            for l in leases.get("dhcp_leases", [])
        ]
        wifi_by_mac: dict[str, dict] = {}
        for radio, stations in rpc.all_assoclists().items():
            for station in stations:
                mac = (station.get("mac") or "").lower()
                wifi_by_mac[mac] = {
                    "radio": radio,
                    "ssid": station.get("ssid"),
                    "signal_dbm": station.get("signal"),
                    "noise_dbm": station.get("noise"),
                    "rx_rate_kbit": station.get("rx", {}).get("rate"),
                    "tx_rate_kbit": station.get("tx", {}).get("rate"),
                    "connected_s": station.get("connected_time"),
                }
        merged: dict[str, dict] = {}
        for lease in dhcp:
            merged[lease["mac"]] = {**lease, "wifi": wifi_by_mac.pop(lease["mac"], None)}
        for mac, wifi in wifi_by_mac.items():
            merged[mac] = {"hostname": "", "ip": None, "mac": mac, "wifi": wifi}
        return {"devices": sorted(merged.values(), key=lambda d: (not d["wifi"], d["hostname"]))}

    return _run(router, collect)


# ---- wifi control ----

def _iface_from_uci(wifi_cfg: dict, match: dict) -> tuple[str, dict]:
    """Find the wireless.* wifi-iface section matching a selector:
    {'section': 'default_radio0'} or {'ssid': 'Home'} or {'device': 'radio0'}."""
    want = {k: v for k, v in match.items() if v}
    for name, section in wifi_cfg.items():
        if section.get(".type") != "wifi-iface":
            continue
        if all(str(section.get(k, "")) == str(v) for k, v in want.items()):
            return name, section
    raise OpError(f"no wifi interface matches {match}")


def list_wifi(router: dict) -> list[dict]:
    def collect(rpc: LuciRpc) -> list[dict]:
        cfg = rpc.uci_get("wireless")
        out = []
        for name, section in cfg.items():
            if section.get(".type") == "wifi-iface":
                out.append({
                    "section": name,
                    "device": section.get("device"),
                    "ssid": section.get("ssid"),
                    "mode": section.get("mode"),
                    "network": section.get("network"),
                    "encryption": section.get("encryption"),
                    "disabled": str(section.get("disabled", "0")) == "1",
                })
        return out

    return _run(router, collect)


def set_wifi_enabled(router: dict, match: dict, enabled: bool) -> None:
    def rpc_fn(rpc: LuciRpc) -> None:
        cfg = rpc.uci_get("wireless")
        section, _ = _iface_from_uci(cfg, match)
        rpc.uci_set("wireless", section, {"disabled": "0" if enabled else "1"})
        rpc.uci_commit("wireless")
        rpc.network_reload()

    section = match.get("section")
    ssh_cmd = None
    if section:
        ssh_cmd = (
            f"uci set wireless.{section}.disabled='{'0' if enabled else '1'}';"
            f"uci commit wireless;wifi reload"
        )
    _run(router, rpc_fn, ssh_cmd)
    db.audit(router["id"], router["name"], "wifi.toggle",
             f"{match} -> {'enabled' if enabled else 'disabled'}")


def reboot(router: dict) -> None:
    def rpc_fn(rpc: LuciRpc) -> None:
        rpc.reboot()

    _run(router, rpc_fn, "reboot")
    db.audit(router["id"], router["name"], "system.reboot", "reboot requested")


# ---- firewall & port forwards ----

def list_firewall(router: dict) -> dict:
    def collect(rpc: LuciRpc) -> dict:
        cfg = rpc.uci_get("firewall")
        forwards, rules = [], []
        for name, section in cfg.items():
            item = {k: v for k, v in section.items() if not k.startswith(".")}
            item["section"] = name
            if section.get(".type") == "redirect":
                forwards.append(item)
            elif section.get(".type") == "rule":
                rules.append(item)
        return {"port_forwards": forwards, "rules": rules}

    return _run(router, collect)


def add_port_forward(router: dict, name: str, proto: str, src_zone: str,
                     src_port: str, dest_ip: str, dest_port: str) -> str:
    def rpc_fn(rpc: LuciRpc) -> str:
        return rpc.uci_add("firewall", "redirect", {
            "name": name,
            "target": "DNAT",
            "src": src_zone,
            "proto": proto,
            "src_dport": src_port,
            "dest": "lan",
            "dest_ip": dest_ip,
            "dest_port": dest_port,
        })

    # uci add via SSH cannot take inline values; do it over RPC only.
    section = _run(router, rpc_fn, None)
    db.audit(router["id"], router["name"], "firewall.add_forward",
             f"{name} {proto} :{src_port} -> {dest_ip}:{dest_port}")
    return section


def delete_firewall_section(router: dict, section: str, config: str = "firewall") -> None:
    if not re.fullmatch(r"[A-Za-z0-9_]+", section):
        raise OpError("invalid section name")
    if config not in ("firewall", "wireless"):
        raise OpError("invalid config")

    def rpc_fn(rpc: LuciRpc) -> None:
        rpc.uci_delete(config, section)
        rpc.uci_commit(config)
        rpc.network_reload()

    _run(router, rpc_fn, f"uci delete {config}.{section};uci commit {config};wifi reload")
    db.audit(router["id"], router["name"], f"firewall.delete_section", f"{config}.{section}")


def set_rule_enabled(router: dict, section: str, enabled: bool, config: str = "firewall") -> None:
    if not re.fullmatch(r"[A-Za-z0-9_]+", section):
        raise OpError("invalid section name")
    set_wifi_style = config == "wireless"
    _run(
        router,
        lambda rpc: (
            rpc.uci_set(config, section, {"enabled": "1" if enabled else "0"}),
            rpc.uci_commit(config),
            rpc.network_reload(),
        ),
        f"uci set {config}.{section}.enabled='{'1' if enabled else '0'}';"
        f"uci commit {config};{'wifi reload' if set_wifi_style else 'fw4 reload'}",
    )
    db.audit(router["id"], router["name"], "firewall.rule_toggle",
             f"{config}.{section} -> {'enabled' if enabled else 'disabled'}")


# ---- parental controls (applied by the scheduler) ----

def set_device_block(router: dict, mac: str, blocked: bool, schedule_name: str) -> None:
    """Block a device by MAC via a firewall rule. The rule carries a marker name
    so the scheduler can find and re-apply its own rules idempotently."""
    if not re.fullmatch(r"[0-9a-fA-F:]{12,17}", mac):
        raise OpError("invalid MAC address")
    marker = re.sub(r"[^a-z0-9]", "", schedule_name.lower())[:32]

    def rpc_fn(rpc: LuciRpc) -> None:
        cfg = rpc.uci_get("firewall")
        existing = None
        for name, section in cfg.items():
            if (
                section.get(".type") == "rule"
                and (section.get("name") or "").startswith(marker)
                and (section.get("src_mac") or "").lower() == mac.lower()
            ):
                existing = name
                break
        if blocked:
            if existing is None:
                rpc.uci_add("firewall", "rule", {
                    "name": f"{marker}_{mac.replace(':', '').lower()}",
                    "src": "lan",
                    "dest": "wan",
                    "src_mac": mac.lower(),
                    "proto": "all",
                    "target": "REJECT",
                    "enabled": "1",
                })
                rpc.uci_commit("firewall")
                rpc.network_reload()
            else:
                rpc.uci_set("firewall", existing, {"enabled": "1"})
                rpc.uci_commit("firewall")
                rpc.network_reload()
        else:
            if existing is not None:
                rpc.uci_set("firewall", existing, {"enabled": "0"})
                rpc.uci_commit("firewall")
                rpc.network_reload()

    _run(router, rpc_fn, None)
    db.audit(router["id"], router["name"], "parental.block",
             f"{mac} -> {'blocked' if blocked else 'unblocked'} ({schedule_name})")


def set_wifi_iface_enabled_silent(router: dict, section: str, enabled: bool) -> None:
    """Like set_wifi_enabled but for scheduler use (already audited by scheduler)."""
    def rpc_fn(rpc: LuciRpc) -> None:
        rpc.uci_set("wireless", section, {"disabled": "0" if enabled else "1"})
        rpc.uci_commit("wireless")
        rpc.network_reload()

    _run(router, rpc_fn, f"uci set wireless.{section}.disabled='{'0' if enabled else '1'}';uci commit wireless;wifi reload")


# ---- bandwidth (interface counters, rates computed by the caller) ----

def interface_stats(router: dict) -> dict:
    """Per-interface byte counters via ubus network.device status."""
    def collect(rpc: LuciRpc) -> dict:
        data = rpc.call_authed("network.device", "status")
        devices = data.get("devices", {}) if isinstance(data, dict) else {}
        out = {}
        for name, dev in devices.items():
            stats = (dev or {}).get("statistics") or {}
            if stats:
                out[name] = {
                    "rx_bytes": stats.get("rx_bytes", 0),
                    "tx_bytes": stats.get("tx_bytes", 0),
                    "up": bool((dev or {}).get("up")),
                }
        return out

    return _run(router, collect)


def compute_rates(prev: tuple | None, cur: tuple) -> dict:
    """prev/cur are (timestamp, {device: {rx_bytes, tx_bytes}}).
    Returns {device: {rx_bps, tx_bps}} or None rates when no baseline exists."""
    now_ts, cur_stats = cur
    out = {}
    for name, s in cur_stats.items():
        rates = {"rx_bps": None, "tx_bps": None, "rx_bytes": s["rx_bytes"], "tx_bytes": s["tx_bytes"]}
        if prev is not None and name in prev[1]:
            dt = now_ts - prev[0]
            if dt > 0:
                p = prev[1][name]
                rates["rx_bps"] = max(0, s["rx_bytes"] - p["rx_bytes"]) / dt
                rates["tx_bps"] = max(0, s["tx_bytes"] - p["tx_bytes"]) / dt
        out[name] = rates
    return out


# ---- schedule cron push (router-side enforcement) ----

def _render_schedule_script(schedule: dict) -> str:
    """ash script installed on the router; `on` = enforce block, `off` = clear."""
    sid = schedule["id"]
    if schedule["target_type"] == "device_mac":
        name = f"owcsched{sid}"
        mac = schedule["target"].lower()
        return f"""#!/bin/sh
# Managed by OpenWrt Control - schedule {sid}. Do not edit.
NAME='{name}'
MAC='{mac}'
IDX=$(uci show firewall | grep "name='$NAME'" | head -n 1 | sed -n 's/^firewall\\.\\@rule\\[\\([0-9]*\\)\\]\\.name=.*/\\1/p')
if [ -n "$IDX" ]; then
  RULE="@rule[$IDX]"
else
  RULE=$(uci add firewall rule)
  uci set firewall.$RULE.name="$NAME"
  uci set firewall.$RULE.src=lan
  uci set firewall.$RULE.dest=wan
  uci set firewall.$RULE.src_mac="$MAC"
  uci set firewall.$RULE.proto=all
  uci set firewall.$RULE.target=REJECT
fi
if [ "$1" = "on" ]; then
  uci set firewall.$RULE.enabled=1
else
  uci set firewall.$RULE.enabled=0
fi
uci commit firewall
fw4 reload
"""
    return f"""#!/bin/sh
# Managed by OpenWrt Control - schedule {sid}. Do not edit.
IFACE='{schedule['target']}'
if [ "$1" = "on" ]; then D=1; else D=0; fi
uci set wireless.$IFACE.disabled=$D
uci commit wireless
wifi reload
"""


def _render_cron_lines(schedule: dict) -> list[str]:
    """Two cron lines per schedule. Our days are Mon=0..Sun=6; cron is Sun=0..Sat=6.
    Overnight windows end on the day after the start day."""
    path = f"/usr/bin/owc-sched-{schedule['id']}"
    start_h, start_m = (int(x) for x in schedule["start_time"].split(":"))
    end_h, end_m = (int(x) for x in schedule["end_time"].split(":"))
    days = sorted(set(schedule["days"]))
    overnight = schedule["start_time"] > schedule["end_time"]
    start_dow = ",".join(str((d + 1) % 7) for d in days)
    end_days = {(d + 1) % 7 for d in days}
    end_dow = ",".join(str(d) for d in sorted(end_days))
    return [
        f"{start_m} {start_h} * * {start_dow} {path} on",
        f"{end_m} {end_h} * * {end_dow} {path} off",
    ]


def push_schedule(router: dict, schedule: dict) -> list[str]:
    """Install the schedule script and cron lines on the router, so the block
    schedule is enforced even while this app is down. Requires SSH."""
    if not router.get("use_ssh"):
        raise OpError("schedule push requires SSH enabled for this router")
    if schedule["start_time"] == schedule["end_time"]:
        raise OpError("a zero-length window cannot be pushed to the router")
    script_path = f"/usr/bin/owc-sched-{schedule['id']}"
    script = _render_schedule_script(schedule)
    lines = _render_cron_lines(schedule)
    ssh = _ssh_for(router)
    ssh.run_raw(
        f"cat > {script_path} <<'OWC_EOF'\n{script}OWC_EOF\nchmod +x {script_path}"
    )
    ssh.run_raw(
        "\n".join(
            [f"sed -i '\\|{script_path}|d' /etc/crontabs/root"]
            + [f"echo '{line}' >> /etc/crontabs/root" for line in lines]
            + ["/etc/init.d/cron restart"]
        )
    )
    db.update_schedule(schedule["id"], {"cron_pushed": True})
    db.audit(router["id"], router["name"], "schedule.push",
             f"{schedule['name']} cron installed: {lines}")
    return lines


def remove_schedule_from_router(router: dict, schedule: dict) -> None:
    """Remove the cron lines, script and (for MAC rules) the firewall rule."""
    if not router.get("use_ssh"):
        raise OpError("schedule removal requires SSH enabled for this router")
    script_path = f"/usr/bin/owc-sched-{schedule['id']}"
    cleanup = [
        f"sed -i '\\|{script_path}|d' /etc/crontabs/root",
        "/etc/init.d/cron restart",
    ]
    if schedule["target_type"] == "device_mac":
        name = f"owcsched{schedule['id']}"
        cleanup += [
            f"IDX=$(uci show firewall | grep \"name='{name}'\" | head -n 1 | sed -n 's/^firewall\\.\\@rule\\[\\([0-9]*\\)\\]\\.name=.*/\\1/p')",
            'if [ -n "$IDX" ]; then uci delete firewall.@rule[$IDX]; uci commit firewall; fw4 reload; fi',
        ]
    cleanup.append(f"rm -f {script_path}")
    result = _ssh_for(router).run_raw("\n".join(cleanup))
    if result["exit_code"] != 0:
        raise OpError(f"cleanup failed on router: {result['stderr'].strip()}")
    db.update_schedule(schedule["id"], {"cron_pushed": False})
    db.audit(router["id"], router["name"], "schedule.unpush", f"{schedule['name']} cron removed")


def run_ssh(router: dict, command: str) -> dict:
    cmd = validate_command(command)
    result = _ssh_for(router).run(cmd)
    db.audit(router["id"], router["name"], "ssh.run", cmd,
             "ok" if result["exit_code"] == 0 else "error")
    return result


__all__ = [
    "OpError", "SshError", "RpcError",
    "status", "devices", "list_wifi", "set_wifi_enabled", "reboot",
    "list_firewall", "add_port_forward", "delete_firewall_section",
    "set_rule_enabled", "set_device_block", "set_wifi_iface_enabled_silent",
    "run_ssh", "interface_stats", "compute_rates",
    "push_schedule", "remove_schedule_from_router",
    "_render_cron_lines", "_render_schedule_script",
]
