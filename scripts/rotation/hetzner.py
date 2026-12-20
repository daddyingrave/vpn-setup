"""Hetzner Cloud API adapter for Primary IPv4 swap and rollback."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


class HetznerClient:
    """Minimal Hetzner Cloud REST client (`Authorization: Bearer`)."""

    def __init__(
        self,
        token: str,
        *,
        api_url: str = "https://api.hetzner.cloud/v1",
        opener: Any = urllib.request.urlopen,
        poll_interval: float = 2.0,
        action_timeout: float = 300.0,
    ) -> None:
        self.token = token.strip()
        self.api_url = api_url.rstrip("/")
        self.opener = opener
        self.poll_interval = poll_interval
        self.action_timeout = action_timeout

    def _request(self, method: str, path: str, payload: Any = None) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.api_url}/{path.lstrip('/')}",
            data=data,
            headers={
                "Authorization": f"Bearer {self.token}",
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
            raise RuntimeError(f"Hetzner {method} /{path} failed HTTP {exc.code}: {err_body}") from exc

    def wait_action(self, action_id: int | str) -> None:
        deadline = time.monotonic() + self.action_timeout
        while time.monotonic() < deadline:
            res = self._request("GET", f"actions/{action_id}")
            action = res.get("action") or {}
            status = str(action.get("status", "")).strip().lower()
            if status == "success":
                return
            if status == "error":
                raise RuntimeError(f"Hetzner action {action_id} failed: {action.get('error', action)}")
            time.sleep(self.poll_interval)
        raise TimeoutError(f"Timed out waiting for Hetzner action {action_id}")

    def get_server(self, server_id: int | str) -> dict[str, Any]:
        res = self._request("GET", f"servers/{server_id}")
        server = res.get("server")
        if not isinstance(server, dict):
            raise RuntimeError(f"Unexpected get_server response: {res!r}")
        return server

    def poweroff_server(self, server_id: int | str) -> None:
        res = self._request("POST", f"servers/{server_id}/actions/poweroff", {})
        action_id = (res.get("action") or {}).get("id")
        if action_id:
            self.wait_action(action_id)

    def poweron_server(self, server_id: int | str) -> None:
        res = self._request("POST", f"servers/{server_id}/actions/poweron", {})
        action_id = (res.get("action") or {}).get("id")
        if action_id:
            self.wait_action(action_id)

    def create_primary_ip(self, *, location: str, name: str) -> tuple[int, str]:
        """Allocate an unassigned Primary IPv4 in `location` with `auto_delete: false`."""
        res = self._request(
            "POST",
            "primary_ips",
            {
                "type": "ipv4",
                "location": location,
                "assignee_type": "server",
                "name": name,
                "auto_delete": False,
            },
        )
        action_id = (res.get("action") or {}).get("id")
        if action_id:
            self.wait_action(action_id)
        pip = res.get("primary_ip") or {}
        return int(pip["id"]), str(pip["ip"]).strip()

    def unassign_primary_ip(self, primary_ip_id: int) -> None:
        res = self._request("POST", f"primary_ips/{primary_ip_id}/actions/unassign", {})
        action_id = (res.get("action") or {}).get("id")
        if action_id:
            self.wait_action(action_id)

    def assign_primary_ip(self, primary_ip_id: int, server_id: int | str) -> None:
        res = self._request(
            "POST",
            f"primary_ips/{primary_ip_id}/actions/assign",
            {"assignee_id": int(server_id), "assignee_type": "server"},
        )
        action_id = (res.get("action") or {}).get("id")
        if action_id:
            self.wait_action(action_id)

    def delete_primary_ip(self, primary_ip_id: int) -> None:
        self._request("DELETE", f"primary_ips/{primary_ip_id}")
