"""Shared inventory, state, nodes.json, known_hosts, screening, and probe helpers."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

HOST_LINE_RE = re.compile(r"^([^\s#;]+)(\s+.*)$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(yaml.safe_dump(state, sort_keys=False, default_flow_style=False), encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


def check_cooldown(
    state: dict[str, Any],
    slot: str,
    *,
    cooldown_hours: int = 6,
    now: datetime | None = None,
) -> tuple[bool, int]:
    """Return (allowed, remaining_seconds) for a per-slot rotation cooldown."""
    cooldowns = (state.get("cooldowns") or {}) if isinstance(state, dict) else {}
    last_raw = str(cooldowns.get(slot, "")).strip()
    if not last_raw:
        return True, 0
    current = now or utc_now()
    last_dt = parse_iso_utc(last_raw)
    elapsed = (current - last_dt).total_seconds()
    cooldown_secs = cooldown_hours * 3600
    if elapsed >= cooldown_secs:
        return True, 0
    return False, int(cooldown_secs - elapsed)


def parse_inventory_hosts(inv_text: str) -> dict[str, dict[str, Any]]:
    """Parse INI host groups and host vars from an Ansible inventory string."""
    sections: dict[str, list[dict[str, Any]]] = {}
    current_section = ""
    for raw_line in inv_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        sec_match = re.match(r"^\[([^\]]+)\]$", line)
        if sec_match:
            current_section = sec_match.group(1).strip()
            sections.setdefault(current_section, [])
            continue
        if ":" in current_section:
            continue
        tokens = line.split()
        alias = tokens[0]
        vars_map: dict[str, str] = {}
        for tok in tokens[1:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                vars_map[k] = v
        sections.setdefault(current_section, []).append({"name": alias, "vars": vars_map})
    return sections


def resolve_ssh_user(inv_text: str, host_name: str, default: str = "operator") -> str:
    """Resolve effective SSH user (`ansible_user`) for `host_name` from an Ansible INI inventory."""
    current_section = ""
    all_vars: dict[str, str] = {}
    group_vars: dict[str, dict[str, str]] = {}
    host_groups: dict[str, list[str]] = {}
    host_inline_vars: dict[str, dict[str, str]] = {}

    for raw_line in inv_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        sec_match = re.match(r"^\[([^\]]+)\]$", line)
        if sec_match:
            current_section = sec_match.group(1).strip()
            continue
        if ":" in current_section:
            group_name, suffix = current_section.split(":", 1)
            if suffix.strip() == "vars" and "=" in line:
                k, v = line.split("=", 1)
                target = all_vars if group_name.strip() == "all" else group_vars.setdefault(group_name.strip(), {})
                target[k.strip()] = v.strip()
            continue
        tokens = line.split()
        alias = tokens[0]
        host_groups.setdefault(alias, []).append(current_section)
        inline = host_inline_vars.setdefault(alias, {})
        for tok in tokens[1:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                inline[k.strip()] = v.strip()

    inline_user = str(host_inline_vars.get(host_name, {}).get("ansible_user", "")).strip()
    if inline_user:
        return inline_user
    for grp in host_groups.get(host_name, []):
        grp_user = str(group_vars.get(grp, {}).get("ansible_user", "")).strip()
        if grp_user:
            return grp_user
    all_user = str(all_vars.get("ansible_user", "")).strip()
    return all_user or default


def update_inventory_host_ip(inv_text: str, host_name: str, new_ip: str) -> str:
    """Update `ansible_host=<ip>` in place for `host_name` while preserving comments and host vars."""
    updated = False
    out_lines: list[str] = []
    in_vars_section = False
    for line in inv_text.splitlines(keepends=True):
        stripped = line.strip()
        sec_match = re.match(r"^\[([^\]]+)\]$", stripped)
        if sec_match:
            in_vars_section = ":" in sec_match.group(1)
            out_lines.append(line)
            continue
        if not in_vars_section and stripped and not stripped.startswith(("#", ";")):
            tokens = stripped.split()
            if tokens[0] == host_name:
                new_line = re.sub(r"(\bansible_host=)\S+", rf"\g<1>{new_ip}", line, count=1)
                if new_line == line and "ansible_host=" not in line:
                    eol = "\n" if line.endswith("\n") else ""
                    new_line = line.rstrip("\r\n") + f" ansible_host={new_ip}{eol}"
                out_lines.append(new_line)
                updated = True
                continue
        out_lines.append(line)
    if not updated:
        raise ValueError(f"Host {host_name!r} not found in inventory")
    return "".join(out_lines)


def is_ip_in_blocked_cidrs(ip: str, blocked_cidrs: list[str]) -> tuple[bool, str]:
    """Return `(True, matched_cidr)` when `ip` falls inside any CIDR in `blocked_cidrs`."""
    addr = ipaddress.ip_address(ip.strip())
    for raw_cidr in blocked_cidrs:
        cidr = str(raw_cidr).strip()
        if not cidr:
            continue
        net = ipaddress.ip_network(cidr, strict=False)
        if addr in net:
            return True, str(net)
    return False, ""


def load_exit_relay_link_port(ansible_dir: Path) -> int:
    """Read the canonical relay-to-exit TCP port from `group_vars/exit/main.yml`."""
    exit_vars_path = ansible_dir / "group_vars" / "exit" / "main.yml"
    doc = yaml.safe_load(exit_vars_path.read_text(encoding="utf-8")) or {}
    port = int(doc["exit"]["xray"]["inbound"]["relay_link"]["port"])
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid relay_link.port {port} in {exit_vars_path}")
    return port


def build_nodes_json(
    inv_text: str,
    secrets_doc: dict[str, Any],
    state_doc: dict[str, Any] | None = None,
    *,
    exit_port: int | None = None,
) -> dict[str, Any]:
    """Render `nodes.json` combining non-secret topology, public keys, and subscriptions health URL."""
    sections = parse_inventory_hosts(inv_text)
    relay_hosts = sections.get("relay") or []
    exit_hosts = sections.get("exit") or []
    sub_hosts = sections.get("subscriptions") or []

    if not relay_hosts:
        raise ValueError("Inventory must define a [relay] host to render nodes.json")
    if not exit_hosts:
        raise ValueError("Inventory must define at least one [exit] host to render nodes.json")

    secrets = secrets_doc.get("secrets") if "secrets" in secrets_doc else secrets_doc
    relay_sec = secrets["relay"]
    exit_sec = secrets["exit"]

    relay_host = relay_hosts[0]
    relay_ip = str(relay_host["vars"].get("ansible_host", "")).strip()
    if not relay_ip:
        raise ValueError(f"Relay host {relay_host['name']!r} is missing ansible_host")

    exit_meta = ((state_doc or {}).get("exits") or {}) if isinstance(state_doc, dict) else {}

    def _infer_provider(host_name: str, idx: int) -> str:
        slot_key = "primary" if idx == 0 else "secondary"
        if isinstance(exit_meta.get(slot_key), dict) and exit_meta[slot_key].get("provider"):
            return str(exit_meta[slot_key]["provider"]).strip()
        lower = host_name.lower()
        if "kamatera" in lower:
            return "kamatera"
        if "hetzner" in lower:
            return "hetzner"
        if "netcup" in lower:
            return "netcup"
        return "custom"

    exits_obj: dict[str, Any] = {}
    for idx, eh in enumerate(exit_hosts[:2]):
        slot_key = "primary" if idx == 0 else "secondary"
        ip = str(eh["vars"].get("ansible_host", "")).strip()
        if not ip:
            raise ValueError(f"Exit host {eh['name']!r} is missing ansible_host")
        exits_obj[slot_key] = {
            "name": eh["name"],
            "provider": _infer_provider(eh["name"], idx),
            "ip": ip,
        }

    exit_tls_obj: dict[str, Any] = {
        "reality_public_key": str(exit_sec["xray"]["reality"]["public_key"]).strip(),
        "reality_short_id": str(exit_sec["xray"]["reality"]["short_ids"][0]).strip(),
        "mldsa65_verify": str(exit_sec["xray"]["mldsa65"]["verify"]).strip(),
    }
    if exit_port is not None:
        exit_tls_obj["port"] = int(exit_port)

    result: dict[str, Any] = {
        "relay": {
            "name": relay_host["name"],
            "ip": relay_ip,
            "reality_public_key": str(relay_sec["xray"]["reality"]["public_key"]).strip(),
            "reality_short_id": str(relay_sec["xray"]["reality"]["short_ids"][0]).strip(),
            "hysteria_cert_hash": str(relay_sec["hysteria"]["cert_hash"]).strip(),
        },
        "exit_tls": exit_tls_obj,
        "exits": exits_obj,
    }

    if sub_hosts:
        sub_domain = str(sub_hosts[0]["vars"].get("subscription_domain", "")).strip()
        if sub_domain:
            result["subscriptions"] = {"health_url": f"https://{sub_domain}/health"}

    return result


def remove_known_host(known_hosts_path: Path, host_ip: str) -> None:
    if not known_hosts_path.is_file():
        return
    kept = []
    for line in known_hosts_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        hosts_col = stripped.split(" ", 1)[0].split(",")
        if host_ip in hosts_col:
            continue
        kept.append(line)
    known_hosts_path.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")


def pin_known_host(known_hosts_path: Path, host_ip: str, *, key_type: str = "ed25519") -> str:
    """Scan SSH host key for `host_ip` and replace any previous entry in `known_hosts_path`."""
    res = subprocess.run(
        ["ssh-keyscan", "-T", "10", "-t", key_type, host_ip],
        text=True,
        capture_output=True,
        check=True,
    )
    entries = [line.strip() for line in res.stdout.splitlines() if line.strip() and not line.startswith("#")]
    if not entries:
        raise RuntimeError(f"ssh-keyscan returned no {key_type} host key for {host_ip}")
    remove_known_host(known_hosts_path, host_ip)
    known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
    existing = known_hosts_path.read_text(encoding="utf-8") if known_hosts_path.is_file() else ""
    prefix = existing if (not existing or existing.endswith("\n")) else (existing + "\n")
    known_hosts_path.write_text(prefix + "\n".join(entries) + "\n", encoding="utf-8")
    return entries[0]


def migrate_known_host(known_hosts_path: Path, old_ip: str, new_ip: str) -> None:
    """Migrate pinned host key from `old_ip` to `new_ip` (for in-place Primary IP swaps)."""
    if old_ip == new_ip:
        return
    if not known_hosts_path.is_file():
        raise FileNotFoundError(f"known_hosts file not found: {known_hosts_path}")
    lines = known_hosts_path.read_text(encoding="utf-8").splitlines()
    migrated: list[str] = []
    matched = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            migrated.append(line)
            continue
        parts = stripped.split(" ", 1)
        hosts_col = parts[0].split(",")
        if new_ip in hosts_col:
            continue
        if old_ip in hosts_col and len(parts) == 2:
            matched = True
            migrated.append(f"{new_ip} {parts[1]}")
        else:
            migrated.append(line)
    if not matched:
        raise ValueError(f"Pinned host key for {old_ip!r} not found in {known_hosts_path}")
    known_hosts_path.write_text("\n".join(migrated) + "\n", encoding="utf-8")


def screen_red_atlas(
    ip: str,
    *,
    base_url: str = "https://atlas.redline.ac/api/v1/ip",
    timeout: float = 15.0,
    opener: Any = urllib.request.urlopen,
) -> tuple[bool, str]:
    """Return `(allowed, status)` for an Exit IP against Red Atlas.

    Allows `open`, `partial`, and `unknown` (`known: false`); rejects `mixed` and `blocked`.
    """
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/{ip}",
        headers={"Accept": "application/json", "User-Agent": "vpn-infra-rotation/1.0"},
    )
    with opener(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("known") is False:
        return True, "unknown"
    subnet = payload.get("subnet") if isinstance(payload.get("subnet"), dict) else {}
    full = payload.get("full") if isinstance(payload.get("full"), dict) else {}
    raw_status = (
        str(subnet.get("status", "")).strip().lower()
        or str(full.get("state", "")).strip().lower()
        or str(payload.get("status", "")).strip().lower()
    )
    if raw_status not in {"open", "partial", "mixed", "blocked"}:
        return True, "unknown"
    if raw_status in {"mixed", "blocked"}:
        return False, raw_status
    return True, raw_status


def check_tcp_port(ip: str, port: int = 443, *, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_ssh(ip: str, *, port: int = 22, timeout: int = 180, poll_interval: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check_tcp_port(ip, port, timeout=5.0):
            return
        time.sleep(poll_interval)
    raise TimeoutError(f"Timed out waiting for SSH on {ip}:{port} after {timeout}s")


def _ssh_args(ssh_key: Path, known_hosts: Path) -> list[str]:
    return [
        "ssh",
        "-i",
        str(ssh_key),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
    ]


def query_relay_observatory_via_ssh(
    relay_ip: str,
    ssh_key: Path,
    known_hosts: Path,
    *,
    user: str = "operator",
    metrics_port: int = 11111,
) -> dict[str, Any]:
    cmd = [*_ssh_args(ssh_key, known_hosts), f"{user}@{relay_ip}", f"curl -fsS http://127.0.0.1:{metrics_port}/debug/vars"]
    res = subprocess.run(cmd, text=True, capture_output=True, check=True)
    return (json.loads(res.stdout).get("observatory") or {}) if res.stdout.strip() else {}


def verify_exit_payload_via_relay_ssh(
    relay_ip: str,
    candidate_exit_ip: str,
    secrets_doc: dict[str, Any],
    ssh_key: Path,
    known_hosts: Path,
    *,
    user: str = "operator",
    exit_port: int = 443,
    probe_url: str = "https://speed.cloudflare.com/__down?bytes=65536",
    min_bytes: int = 65536,
) -> tuple[bool, int, str]:
    """Run an ephemeral Xray client on the Relay host to verify >= 64 KB download through `candidate_exit_ip`."""
    secrets = secrets_doc.get("secrets") if "secrets" in secrets_doc else secrets_doc
    exit_sec = secrets["exit"]["xray"]
    relay_to_exit_id = str(secrets["links"]["relay_to_exit"]["id"]).strip()

    probe_cfg = {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "probe-socks",
                "listen": "127.0.0.1",
                "port": 18443,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            }
        ],
        "outbounds": [
            {
                "tag": "candidate-exit",
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": candidate_exit_ip,
                            "port": int(exit_port),
                            "users": [{"id": relay_to_exit_id, "encryption": "none"}],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "xhttp",
                    "xhttpSettings": {"path": "/api/v2/telemetry/sync", "mode": "stream-one"},
                    "security": "reality",
                    "realitySettings": {
                        "serverName": "www.schneider-electric.com",
                        "fingerprint": "chrome",
                        "password": str(exit_sec["reality"]["public_key"]).strip(),
                        "shortId": str(exit_sec["reality"]["short_ids"][0]).strip(),
                        "mldsa65Verify": str(exit_sec["mldsa65"]["verify"]).strip(),
                    },
                },
            }
        ],
    }

    remote_script = (
        "set -euo pipefail\n"
        "TMP=$(mktemp -d /tmp/xray-rot-probe.XXXXXX)\n"
        "trap 'if [ -f \"$TMP/pid\" ]; then kill $(cat \"$TMP/pid\") 2>/dev/null || true; fi; rm -rf \"$TMP\"' EXIT\n"
        "cat > \"$TMP/cfg.json\"\n"
        "/usr/local/bin/xray run -config \"$TMP/cfg.json\" >/dev/null 2>&1 &\n"
        "echo $! > \"$TMP/pid\"\n"
        "for _ in $(seq 1 20); do ss -H -tln sport = :18443 | grep -q 18443 && break; sleep 0.25; done\n"
        f"curl -fsS --noproxy '' -x socks5h://127.0.0.1:18443 --connect-timeout 6 --max-time 15 -o /dev/null -w '%{{size_download}}' '{probe_url}'\n"
    )
    res = subprocess.run(
        [*_ssh_args(ssh_key, known_hosts), f"{user}@{relay_ip}", remote_script],
        input=json.dumps(probe_cfg),
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        return False, 0, res.stderr.strip() or f"probe exited {res.returncode}"
    try:
        nbytes = int(res.stdout.strip())
    except ValueError:
        return False, 0, f"unexpected size output: {res.stdout!r}"
    return (nbytes >= min_bytes), nbytes, ("" if nbytes >= min_bytes else f"only {nbytes} bytes (< {min_bytes})")


def verify_globalping_ru(
    relay_ip: str,
    bearer: str,
    *,
    api_url: str = "https://api.globalping.io/v1/measurements",
    min_ratio: float = 0.5,
    opener: Any = urllib.request.urlopen,
) -> tuple[bool, int, int, float]:
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "vpn-infra-rotation/1.0"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"

    meas_id = ""
    for limit in (4, 2):
        payload = json.dumps(
            {
                "type": "mtr",
                "target": relay_ip,
                "measurementOptions": {"protocol": "TCP", "port": 443, "packets": 3},
                "locations": [{"country": "RU", "tags": ["eyeball-network"], "limit": limit}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(api_url, data=payload, headers=headers, method="POST")
        try:
            with opener(req, timeout=15.0) as resp:
                meas_id = str(json.loads(resp.read().decode("utf-8")).get("id", "")).strip()
                break
        except urllib.error.HTTPError as exc:
            if exc.code == 422 and limit == 4:
                continue
            raise
    if not meas_id:
        raise RuntimeError("Globalping returned empty measurement ID")

    deadline = time.monotonic() + 45.0
    while True:
        poll_req = urllib.request.Request(f"{api_url.rstrip('/')}/{meas_id}", headers={"Accept": "application/json"})
        with opener(poll_req, timeout=15.0) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        if doc.get("status") != "in-progress" or time.monotonic() >= deadline:
            results = doc.get("results") or []
            total = len(results)
            reachable = 0
            for entry in results:
                res = entry.get("result") or {}
                hops = res.get("hops") or []
                if res.get("status") == "finished" and hops:
                    stats = (hops[-1] or {}).get("stats") or {}
                    if float(stats.get("rcv", 0) or 0) > 0:
                        reachable += 1
            ratio = (reachable / total) if total else 0.0
            return (total > 0 and ratio >= min_ratio), total, reachable, ratio
        time.sleep(2.0)


def notify_telegram(
    bot_token: str,
    chat_id: str,
    message: str,
    *,
    opener: Any = urllib.request.urlopen,
) -> None:
    if not bot_token.strip() or not chat_id.strip():
        return
    url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    body = json.dumps(
        {
            "chat_id": chat_id.strip(),
            "text": message,
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with opener(req, timeout=15.0):
        return
