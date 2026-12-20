"""Kamatera REST API adapter for blue-green exit VM provisioning and termination."""

from __future__ import annotations

import json
import secrets
import string
import time
import urllib.error
import urllib.request
from typing import Any


def generate_throwaway_password(length: int = 24) -> str:
    """Generate a throwaway password satisfying Kamatera's complexity requirements (SSH keys still required)."""
    if length < 12:
        length = 12
    required = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
    ]
    alphabet = string.ascii_letters + string.digits
    rest = [secrets.choice(alphabet) for _ in range(length - len(required))]
    chars = required + rest
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


class KamateraClient:
    """Minimal Kamatera Cloud REST client (`AuthClientId` + `AuthSecret`)."""

    def __init__(
        self,
        client_id: str,
        secret: str,
        *,
        api_url: str = "https://cloudcli.cloudwm.com",
        opener: Any = urllib.request.urlopen,
        poll_interval: float = 5.0,
        queue_timeout: float = 900.0,
    ) -> None:
        self.client_id = client_id.strip()
        self.secret = secret.strip()
        self.api_url = api_url.rstrip("/")
        self.opener = opener
        self.poll_interval = poll_interval
        self.queue_timeout = queue_timeout

    def _request(self, method: str, path: str, payload: Any = None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.api_url}/{path.lstrip('/')}",
            data=data,
            headers={
                "AuthClientId": self.client_id,
                "AuthSecret": self.secret,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "vpn-infra-rotation/1.0",
            },
            method=method,
        )
        try:
            with self.opener(req, timeout=30.0) as resp:
                raw = resp.read().decode("utf-8").strip()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError(f"Kamatera {method} /{path} failed HTTP {exc.code}: {err_body}") from exc

    def wait_command(self, command_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.queue_timeout
        while time.monotonic() < deadline:
            res = self._request("GET", f"service/queue?id={command_id}")
            commands = res if isinstance(res, list) else []
            if len(commands) == 1:
                cmd = commands[0]
                status = str(cmd.get("status", "")).strip().lower()
                if status == "complete":
                    return cmd
                if status == "error":
                    raise RuntimeError(f"Kamatera command {command_id} failed: {cmd.get('log', cmd)}")
            time.sleep(self.poll_interval)
        raise TimeoutError(f"Timed out waiting for Kamatera queue command {command_id}")

    def create_server(
        self,
        *,
        name: str,
        datacenter: str,
        image: str,
        ssh_pubkey: str,
        cpu: str = "1B",
        ram_mb: int = 1024,
        disk_gb: int = 20,
        billing_cycle: str = "hourly",
    ) -> tuple[str, str, str]:
        """Create a Kamatera server and return `(server_id, server_name, public_ipv4)`."""
        pw = generate_throwaway_password()
        body = {
            "name": name,
            "password": pw,
            "passwordValidate": pw,
            "ssh-key": ssh_pubkey.strip(),
            "datacenter": datacenter,
            "image": image,
            "cpu": cpu,
            "ram": ram_mb,
            "disk": f"size={disk_gb}",
            "dailybackup": "no",
            "managed": "no",
            "network": "name=wan,ip=auto",
            "quantity": "1",
            "billingcycle": billing_cycle,
            "poweronaftercreate": "yes",
        }
        res = self._request("POST", "service/server", body)
        cmd_ids = res if isinstance(res, list) else (res.get("commandIds") or [])
        if not cmd_ids:
            raise RuntimeError(f"Kamatera create_server returned unexpected payload: {res!r}")
        cmd = self.wait_command(str(cmd_ids[0]))
        created_name = name
        for line in str(cmd.get("log", "")).splitlines():
            if line.startswith("Name: "):
                created_name = line[len("Name: ") :].strip()
                break

        info_list = self._request("POST", "service/server/info", {"name": created_name})
        if not isinstance(info_list, list) or not info_list:
            raise RuntimeError(f"Kamatera server/info did not return created server {created_name!r}")
        info = info_list[0]
        server_id = str(info.get("id", "")).strip()
        public_ip = ""
        for net_cfg in info.get("networks") or []:
            net_name = str(net_cfg.get("network", ""))
            ips = net_cfg.get("ips") or []
            if net_name.startswith("wan-") and ips:
                public_ip = str(ips[0]).strip()
                break
        if not server_id or not public_ip:
            raise RuntimeError(f"Kamatera server info missing id/wan IP: {info!r}")
        return server_id, created_name, public_ip

    def terminate_server(self, server_id: str) -> None:
        res = self._request("POST", "service/server/terminate", {"id": server_id, "force": True})
        cmd_ids = res if isinstance(res, list) else (res.get("commandIds") or [])
        if cmd_ids:
            self.wait_command(str(cmd_ids[0]))
