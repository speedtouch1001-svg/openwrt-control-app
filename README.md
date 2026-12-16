# OpenWrt Control

A self-hosted web app to control OpenWrt routers from one dashboard: see connected
devices, toggle WiFi networks, reboot, manage port forwards and firewall rules, and
set parental-control schedules (block a device by MAC or switch a WiFi interface on
a weekly time window).

## How it talks to your router

Two channels, per router, chosen per operation:

- **LuCI RPC (HTTP/JSON)** — the same API the LuCI web UI uses (`rpcd` ubus over
  HTTP). Used for everything routine: status, DHCP leases, WiFi associations, uci
  reads/writes, WiFi toggle, reboot. Requires `rpcd` with `uhttpd-mod-ubus` and
  `luci-mod-rpc` (both preinstalled on most recent OpenWrt images; install with
  `opkg install luci-mod-rpc` if missing).
- **SSH** — fallback for the "Advanced" console and for routers where RPC is
  unavailable. Uses a strict command allowlist (`uci`, `wifi reload`, `iwinfo`,
  `logread`, `ubus call`, `cat /etc/config/*`, ...) and rejects shell chaining
  (`;`, `|`, `&&`, backticks, `$(...)`).

Enable the SSH fallback on a router to get both.

## Run it

```bash
pip install -r requirements.txt
OPENWRT_CONTROL_PASSWORD=choose-a-password uvicorn app.main:app --host 0.0.0.0 --port 8728
```

Open `http://<this-host>:8728` and sign in with the app password.
(Omit `OPENWRT_CONTROL_PASSWORD` to run without a login — only sensible on a
trusted, LAN-only host.)

Data (routers, schedules, audit log) lives in a SQLite file
(`data/control.db`, override with `OPENWRT_CONTROL_DB`), created with `0600`
permissions. Router passwords are stored in that file — keep the host trusted and
the file out of backups you don't encrypt.

## Parental controls

Schedules run inside the app: a background loop checks each enabled schedule
every 30 seconds and applies the change on transitions only (so it never spams
the router with commits):

- **Block device (MAC)** — adds a `REJECT` firewall rule for that source MAC on
  lan→wan, named after the schedule, and enables/disables it at window edges.
  The rule is marked with the schedule name so re-apply is idempotent.
- **Disable WiFi interface** — sets `wireless.<section>.disabled` and reloads.

Windows support overnight spans (e.g. 22:00–07:00 attributed to the start day).
Times are interpreted in the app server's local timezone.

## Safety model

- Every write (WiFi toggle, firewall change, reboot, schedule apply, SSH run) is
  written to the audit log, visible in the UI.
- Reboot, WiFi toggles and firewall deletes ask for confirmation in the UI.
- SSH commands are allowlisted; no arbitrary shell.

## API

All endpoints live under `/api` (Bearer-token auth when a password is set):

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/login` | Get a token |
| GET/POST/PATCH/DELETE | `/api/routers[/{id}]` | Manage the fleet |
| POST | `/api/routers/{id}/test` | Connection test |
| GET | `/api/routers/{id}/status` · `/devices` · `/wifi` · `/firewall` | Read state |
| POST | `/api/routers/{id}/wifi/toggle` · `/reboot` · `/ssh` | Control |
| POST | `/api/routers/{id}/firewall/forwards` | Add port forward |
| DELETE | `/api/routers/{id}/firewall/{config}/{section}` | Delete uci section |
| GET/POST/PATCH/DELETE | `/api/schedules[/{id}]` | Parental schedules |
| GET | `/api/audit` | Audit log |

## Tests

```bash
python -m pytest tests/ -q
```

## Roadmap ideas

- Natural-language assistant layer on top of the API ("turn off the kids' WiFi").
- Router-side cron push for schedules that must run even when the app is down.
- Bandwidth/traffic monitoring per device.
