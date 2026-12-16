"""LuCI/ubus JSON-RPC client for OpenWrt.

Talks to rpcd's ubus endpoint over HTTP(S), the same interface the LuCI web
interface uses. Works on a stock OpenWrt install with rpcd + luci-mod-rpc (or
uhttpd-mod-ubus) enabled.
"""
from __future__ import annotations

import httpx


class RpcError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class LuciRpc:
    """JSON-RPC 2.0 client for the OpenWrt ubus HTTP endpoint."""

    def __init__(
        self,
        host: str,
        username: str = "root",
        password: str = "",
        port: int | None = None,
        use_https: bool = False,
        timeout: float = 10.0,
    ):
        scheme = "https" if use_https else "http"
        self.url = f"{scheme}://{host}:{port or (443 if use_https else 80)}/ubus"
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session_id = "00000000000000000000000000000000"
        self._client = httpx.Client(timeout=timeout, verify=False)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "LuciRpc":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _post(self, payload: dict) -> dict:
        try:
            resp = self._client.post(self.url, json=payload)
        except httpx.HTTPError as exc:
            raise RpcError(f"connection failed: {exc}") from exc
        if resp.status_code == 404:
            raise RpcError(
                "ubus endpoint not found (is rpcd with uhttpd-mod-ubus installed?)",
                code=404,
            )
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RpcError(data["error"].get("message", "rpc error"), code=data["error"].get("code"))
        return data.get("result", [])

    def call(self, obj: str, method: str, params: dict | None = None) -> object:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "call",
            "params": [self.session_id, obj, method, params or {}],
        }
        result = self._post(payload)
        if not isinstance(result, list) or len(result) < 2:
            raise RpcError(f"unexpected rpc result for {obj}.{method}: {result!r}")
        status, data = result[0], result[1]
        if status != 0:
            if status == 6:
                raise RpcError("not authenticated (bad credentials or expired session)", code=6)
            raise RpcError(f"{obj}.{method} failed with ubus status {status}", code=status)
        return data

    def login(self) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "call",
            "params": [
                "00000000000000000000000000000000",
                "session",
                "login",
                {"username": self.username, "password": self.password},
            ],
        }
        result = self._post(payload)
        if not isinstance(result, list) or len(result) < 2 or result[0] != 0:
            raise RpcError(
                f"login failed: ubus status {result[0] if isinstance(result, list) else result!r}",
                code=result[0] if isinstance(result, list) else None,
            )
        session = result[1]
        self.session_id = session.get("ubus_rpc_session")
        if not self.session_id:
            raise RpcError("login succeeded but no session token returned")

    def call_authed(self, obj: str, method: str, params: dict | None = None) -> object:
        """Call, logging in first if the session is missing or expired."""
        try:
            return self.call(obj, method, params)
        except RpcError as exc:
            if exc.code != 6:
                raise
            self.login()
            return self.call(obj, method, params)

    # ---- convenience wrappers ----

    def board_info(self) -> dict:
        return self.call_authed("system", "board")

    def system_info(self) -> dict:
        return self.call_authed("system", "info")

    def dhcp_leases(self) -> dict:
        data = self.call_authed("luci-rpc", "getDHCPLeases")
        if not isinstance(data, dict):
            raise RpcError("getDHCPLeases returned unexpected data (is luci-mod-rpc installed?)")
        return data

    def wireless_devices(self) -> dict:
        data = self.call_authed("luci-rpc", "getWirelessDevices")
        if not isinstance(data, dict):
            raise RpcError("getWirelessDevices returned unexpected data (is luci-mod-rpc installed?)")
        return data

    def assoclist(self, device: str) -> list:
        data = self.call_authed("iwinfo", "assoclist", {"device": device})
        if not isinstance(data, dict):
            return []
        return data.get("results", [])

    def all_assoclists(self) -> dict:
        """assoclist per radio device, e.g. {"radio0": [...], "radio1": [...]}"""
        radios = self.wireless_devices()
        out: dict[str, list] = {}
        for name in radios.get("radios", {}):
            try:
                out[name] = self.assoclist(name)
            except RpcError:
                out[name] = []
        return out

    def uci_get(self, config: str) -> dict:
        """Full config dump as {section_name: {'.name':..., '.type':..., options...}}"""
        data = self.call_authed("uci", "get", {"config": config})
        if isinstance(data, dict) and "values" in data:
            return data["values"]
        return data if isinstance(data, dict) else {}

    def uci_set(self, config: str, section: str, values: dict) -> None:
        self.call_authed("uci", "set", {"config": config, "section": section, "values": values})

    def uci_add(self, config: str, sec_type: str, values: dict | None = None, name: str | None = None) -> str:
        params: dict = {"config": config, "type": sec_type, "values": values or {}}
        if name:
            params["name"] = name
        data = self.call_authed("uci", "add", params)
        if isinstance(data, dict) and "section" in data:
            return data["section"]
        raise RpcError("uci add returned no section name")

    def uci_delete(self, config: str, section: str, option: str | None = None) -> None:
        params: dict = {"config": config, "section": section}
        if option:
            params["option"] = option
        self.call_authed("uci", "delete", params)

    def uci_commit(self, config: str) -> None:
        self.call_authed("uci", "commit", {"config": config})

    def network_reload(self) -> None:
        self.call_authed("network", "reload")

    def reboot(self) -> None:
        self.call_authed("system", "reboot")
