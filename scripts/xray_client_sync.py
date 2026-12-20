#!/usr/bin/env python3
"""Zero-restart Xray relay client sync helper (VLESS client-in + Hysteria2 hy2-in).

Subcommands:
  check-drift --live <config.json> --candidate <config.json>
      Exit 0 if only inbounds[client-in|hy2-in].settings.clients differ;
      exit 2 if any structural field differs (operator must run deploy/relay.yml).

  sync --config <candidate.json> --server 127.0.0.1:10085 --xray-bin /usr/local/bin/xray
       [--monitor-email homelab-monitor] [--apply]
      Reads desired clients from <candidate.json>, queries live users via
      `xray api inbounduser`, computes add/rotate/remove per inbound, and
      (with --apply) applies via `xray api rmu` / `adu`, then verifies live parity.
      Never prints client UUIDs or hy2_auth secrets.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
from typing import Any

MANAGED_INBOUNDS = {
    "client-in": ("vless", "id"),
    "hy2-in": ("hysteria", "auth"),
}


def strip_managed_clients(config: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of config with managed inbound clients cleared."""
    stripped = copy.deepcopy(config)
    for inbound in stripped.get("inbounds", []):
        tag = inbound.get("tag")
        if tag in MANAGED_INBOUNDS and isinstance(inbound.get("settings"), dict):
            inbound["settings"]["clients"] = []
    return stripped


def find_drift_paths(live: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    """Return top-level/inbound labels that differ after stripping managed clients."""
    a = strip_managed_clients(live)
    b = strip_managed_clients(candidate)
    if a == b:
        return []
    diffs: list[str] = []
    for key in sorted(set(a) | set(b)):
        if a.get(key) != b.get(key):
            diffs.append(key)
    return diffs


def extract_desired_users(
    config: dict[str, Any],
    *,
    monitor_email: str,
) -> dict[str, tuple[dict[str, Any], dict[str, str]]]:
    """Map managed tag -> (inbound_meta, {email: credential})."""
    by_tag = {
        inb.get("tag"): inb
        for inb in config.get("inbounds", [])
        if inb.get("tag") in MANAGED_INBOUNDS
    }
    result: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
    for tag, (expected_proto, cred_key) in MANAGED_INBOUNDS.items():
        if tag not in by_tag:
            raise ValueError(f"Missing managed inbound '{tag}' in candidate config.")
        inbound = by_tag[tag]
        if inbound.get("protocol") != expected_proto:
            raise ValueError(
                f"Inbound '{tag}' protocol mismatch: expected '{expected_proto}', got '{inbound.get('protocol')}'."
            )
        port = inbound.get("port")
        if not isinstance(port, int) or port <= 0:
            raise ValueError(f"Inbound '{tag}' must define a positive integer port.")
        clients = inbound.get("settings", {}).get("clients", [])
        if not isinstance(clients, list):
            raise ValueError(f"Inbound '{tag}' settings.clients must be a list.")
        users: dict[str, str] = {}
        seen_creds: set[str] = set()
        for entry in clients:
            email = entry.get("email")
            cred = entry.get(cred_key)
            if not isinstance(email, str) or not email.strip():
                raise ValueError(f"Inbound '{tag}' contains a client without a non-empty email.")
            if not isinstance(cred, str) or not cred.strip():
                raise ValueError(f"Inbound '{tag}' client '{email}' is missing '{cred_key}'.")
            if email in users:
                raise ValueError(f"Inbound '{tag}' contains duplicate email '{email}'.")
            if cred in seen_creds:
                raise ValueError(f"Inbound '{tag}' contains duplicate '{cred_key}' for email '{email}'.")
            if tag == "hy2-in" and email == monitor_email:
                raise ValueError(f"Reserved monitor email '{monitor_email}' must not appear in '{tag}'.")
            users[email] = cred
            seen_creds.add(cred)
        if tag == "client-in" and monitor_email not in users:
            raise ValueError(f"Expected monitor email '{monitor_email}' to remain present in '{tag}'.")
        result[tag] = ({"protocol": expected_proto, "port": port}, users)
    return result


def parse_live_users(raw_json: str, tag: str) -> dict[str, list[str]]:
    """Parse `xray api inbounduser` JSON output into {email: [credentials]}."""
    _, cred_key = MANAGED_INBOUNDS[tag]
    data = json.loads(raw_json) if raw_json.strip() else {}
    users: dict[str, list[str]] = {}
    for entry in data.get("users", []) or []:
        email = entry.get("email", "")
        account = entry.get("account") or {}
        cred = account.get(cred_key, "")
        users.setdefault(email, []).append(cred)
    return users


def compute_sync_plan(
    desired: dict[str, str],
    live: dict[str, list[str]],
    *,
    protected_emails: set[str] | None = None,
) -> dict[str, list[str]]:
    """Compute sorted remove / rotate / add email lists for one inbound."""
    protected = protected_emails or set()
    remove = sorted(e for e in live if e not in desired and e not in protected)
    rotate = sorted(
        e
        for e, wanted_cred in desired.items()
        if e in live and live[e] != [wanted_cred]
    )
    add = sorted(e for e in desired if e not in live)
    return {"remove": remove, "rotate": rotate, "add": add}


def build_adu_payload(
    tag: str,
    inbound_meta: dict[str, Any],
    desired: dict[str, str],
    emails: list[str],
) -> dict[str, Any]:
    """Build the minimal JSON config accepted by `xray api adu` (port is required)."""
    proto, cred_key = MANAGED_INBOUNDS[tag]
    clients = [{cred_key: desired[e], "email": e} for e in emails]
    settings: dict[str, Any] = {"clients": clients}
    if proto == "vless":
        settings["decryption"] = "none"
    elif proto == "hysteria":
        settings["version"] = 2
    return {
        "inbounds": [
            {
                "tag": tag,
                "port": inbound_meta["port"],
                "protocol": proto,
                "settings": settings,
            }
        ]
    }


def run_xray_api(xray_bin: str, args: list[str]) -> str:
    proc = subprocess.run(
        [xray_bin, "api", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"xray api {args[0]} failed (rc={proc.returncode}): {err}")
    return proc.stdout


def query_live_users(xray_bin: str, server: str, tag: str) -> dict[str, list[str]]:
    out = run_xray_api(xray_bin, ["inbounduser", f"--server={server}", f"-tag={tag}"])
    return parse_live_users(out, tag)


def apply_sync(
    config: dict[str, Any],
    *,
    xray_bin: str,
    server: str,
    monitor_email: str,
    apply: bool,
) -> tuple[bool, dict[str, dict[str, list[str]]]]:
    """Compute (and optionally apply + verify) client sync across managed inbounds.

    Returns (changed, plans_by_tag).
    """
    desired_by_tag = extract_desired_users(config, monitor_email=monitor_email)
    plans: dict[str, dict[str, list[str]]] = {}
    changed = False

    for tag, (meta, desired) in desired_by_tag.items():
        protected = {monitor_email} if tag == "client-in" else set()
        live = query_live_users(xray_bin, server, tag)
        plan = compute_sync_plan(desired, live, protected_emails=protected)
        plans[tag] = plan
        has_ops = any(plan[k] for k in ("remove", "rotate", "add"))
        if not has_ops:
            continue
        changed = True
        if not apply:
            continue

        rmu_emails = plan["remove"] + plan["rotate"]
        if rmu_emails:
            # Remove rotated emails before re-adding: Hysteria2 Validator.Add()
            # indexes by auth and does not evict an older auth for the same email.
            rmu_out = run_xray_api(
                xray_bin,
                ["rmu", f"--server={server}", f"-tag={tag}", *rmu_emails],
            )
            if f"Removed {len(rmu_emails)} user(s) in total." not in rmu_out:
                raise RuntimeError(f"Unexpected rmu output for '{tag}': {rmu_out.strip()}")

        adu_emails = plan["rotate"] + plan["add"]
        if adu_emails:
            payload = build_adu_payload(tag, meta, desired, adu_emails)
            with tempfile.TemporaryDirectory(prefix="xray-adu-") as tmpdir:
                payload_path = os.path.join(tmpdir, "users.json")
                fd = os.open(payload_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
                adu_out = run_xray_api(
                    xray_bin,
                    ["adu", f"--server={server}", payload_path],
                )
            if f"Added {len(adu_emails)} user(s) in total." not in adu_out:
                raise RuntimeError(f"Unexpected adu output for '{tag}': {adu_out.strip()}")

        # Re-read live state to prove exact parity (catches silent partial failures).
        after = query_live_users(xray_bin, server, tag)
        verify_plan = compute_sync_plan(desired, after, protected_emails=protected)
        if any(verify_plan[k] for k in ("remove", "rotate", "add")):
            raise RuntimeError(f"Post-sync verification failed for '{tag}': {verify_plan}")

    return changed, plans


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-restart Xray client sync helper.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_drift = sub.add_parser("check-drift")
    p_drift.add_argument("--live", required=True)
    p_drift.add_argument("--candidate", required=True)

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--config", required=True)
    p_sync.add_argument("--server", required=True)
    p_sync.add_argument("--xray-bin", default="/usr/local/bin/xray")
    p_sync.add_argument("--monitor-email", default="homelab-monitor")
    p_sync.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "check-drift":
        with open(args.live, encoding="utf-8") as fh:
            live = json.load(fh)
        with open(args.candidate, encoding="utf-8") as fh:
            candidate = json.load(fh)
        diffs = find_drift_paths(live, candidate)
        if diffs:
            print(
                f"Structural config drift outside managed clients detected in: {', '.join(diffs)}. "
                "Run deploy/relay.yml instead of sync-clients.yml.",
                file=sys.stderr,
            )
            return 2
        print("OK: only managed inbound clients differ (or configs are identical).")
        return 0

    with open(args.config, encoding="utf-8") as fh:
        config = json.load(fh)
    changed, plans = apply_sync(
        config,
        xray_bin=args.xray_bin,
        server=args.server,
        monitor_email=args.monitor_email,
        apply=args.apply,
    )
    print(json.dumps({"changed": changed, "applied": bool(args.apply), "plans": plans}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
