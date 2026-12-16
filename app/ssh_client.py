"""SSH fallback client for operations the RPC API cannot do (or when rpcd's
uci/file objects are unavailable). Only a strict allowlist of command prefixes
is permitted.
"""
from __future__ import annotations

import shlex

import paramiko

ALLOWED_PREFIXES = (
    "uci show",
    "uci get",
    "uci set",
    "uci add",
    "uci delete",
    "uci commit",
    "uci revert",
    "wifi reload",
    "wifi up",
    "wifi down",
    "ubus call",
    "cat /etc/config/",
    "cat /tmp/dhcp.leases",
    "iwinfo",
    "logread",
    "uptime",
    "uname",
    "cat /proc/loadavg",
    "cat /proc/net/arp",
    "echo",
)


class SshError(Exception):
    pass


def validate_command(command: str) -> str:
    cmd = command.strip()
    if any(c in cmd for c in (";", "|", "&", "`", "$(", "\n")):
        raise SshError("command chaining/shell metacharacters are not allowed")
    if not cmd.startswith(ALLOWED_PREFIXES):
        raise SshError(f"command not allowed: {shlex.quote(cmd.split(' ', 1)[0])} ...")
    return cmd


class SshRouter:
    def __init__(
        self,
        host: str,
        username: str = "root",
        password: str = "",
        port: int = 22,
        timeout: float = 10.0,
    ):
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.timeout = timeout

    def _connect(self) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                timeout=self.timeout,
                allow_agent=False,
                look_for_keys=False,
            )
        except Exception as exc:
            raise SshError(f"ssh connection failed: {exc}") from exc
        return client

    def run(self, command: str) -> dict:
        cmd = validate_command(command)
        return self.run_raw(cmd)

    def run_raw(self, command: str) -> dict:
        """Run a command without the allowlist. Only for app-generated commands
        (schedule cron push); never pass user input here."""
        client = self._connect()
        try:
            _, stdout, stderr = client.exec_command(cmd, timeout=self.timeout)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()
            return {"exit_code": code, "stdout": out, "stderr": err}
        except Exception as exc:
            raise SshError(f"ssh command failed: {exc}") from exc
        finally:
            client.close()
