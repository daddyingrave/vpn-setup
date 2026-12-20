#!/usr/bin/env python3
"""Approval-gated exit rotation CLI (Kamatera blue-green and Hetzner Primary IPv4 swap)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.rotation.common import (
    build_nodes_json,
    check_cooldown,
    check_tcp_port,
    format_iso_utc,
    is_ip_in_blocked_cidrs,
    load_exit_relay_link_port,
    load_state,
    migrate_known_host,
    notify_telegram,
    parse_inventory_hosts,
    pin_known_host,
    query_relay_observatory_via_ssh,
    remove_known_host,
    resolve_ssh_user,
    save_state,
    screen_red_atlas,
    update_inventory_host_ip,
    utc_now,
    verify_exit_payload_via_relay_ssh,
    wait_for_ssh,
)
from scripts.rotation.hetzner import HetznerClient
from scripts.rotation.kamatera import KamateraClient


def _find_slot_meta(state: dict[str, Any], slot: str, inv_exits: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    exits_meta = state.get("exits") or {}
    for idx, key in enumerate(("primary", "secondary")):
        entry = exits_meta.get(key)
        if isinstance(entry, dict) and str(entry.get("provider", "")).strip().lower() == slot:
            meta = dict(entry)
            host = str(meta.get("host", "")).strip()
            if not host:
                matched = next((eh["name"] for eh in inv_exits if slot in eh["name"].lower()), None)
                if not matched and idx < len(inv_exits):
                    matched = inv_exits[idx]["name"]
                if not matched:
                    break
                host = matched
                meta["host"] = host
            return host, meta
    for eh in inv_exits:
        if slot in eh["name"].lower():
            return eh["name"], {"host": eh["name"], "provider": slot}
    raise ValueError(f"Could not resolve exit host in inventory/state for slot {slot!r}")


def _set_slot_meta(state: dict[str, Any], slot: str, host_name: str, meta: dict[str, Any]) -> None:
    exits_meta = state.setdefault("exits", {})
    for key in ("primary", "secondary"):
        entry = exits_meta.get(key)
        if isinstance(entry, dict) and (entry.get("host") == host_name or entry.get("provider") == slot):
            exits_meta[key] = meta
            return
    target_key = "primary" if slot == "kamatera" else "secondary"
    exits_meta[target_key] = meta


def run_ansible_playbook(
    playbook: str,
    inventory_name: str,
    *,
    ansible_dir: Path,
    known_hosts_path: Path,
    limit: str = "",
) -> None:
    cmd = ["ansible-playbook", playbook, "-i", inventory_name]
    if limit:
        cmd.extend(["--limit", limit])
    env = dict(os.environ)
    env["ANSIBLE_HOST_KEY_CHECKING"] = "True"
    env["ANSIBLE_SSH_ARGS"] = (
        f"-o ControlMaster=auto -o ControlPersist=60s -o StrictHostKeyChecking=yes -o UserKnownHostsFile={known_hosts_path}"
    )
    subprocess.run(cmd, cwd=ansible_dir, env=env, check=True)


def run_preflight(
    *,
    slot: str,
    host_name: str,
    target_ip: str,
    relay_ip: str,
    secrets_doc: dict[str, Any],
    ssh_key_path: Path,
    known_hosts_path: Path,
    relay_user: str = "operator",
    exit_port: int = 443,
    tcp_check_fn: Callable[[str, int], bool] = check_tcp_port,
    observatory_fn: Callable[..., dict[str, Any]] = query_relay_observatory_via_ssh,
    relay_payload_fn: Callable[..., tuple[bool, int, str]] = verify_exit_payload_via_relay_ssh,
) -> tuple[bool, str]:
    """Verify dual-vantage TSPU signature: Spain TCP `exit_port` UP and Relay path failed/frozen."""
    spain_up = tcp_check_fn(target_ip, exit_port)
    if not spain_up:
        return False, (
            f"Aborting {slot} rotation: Spain vantage TCP {exit_port} to {target_ip} failed "
            "(host appears down globally)."
        )

    obs = (
        observatory_fn(relay_ip, ssh_key_path, known_hosts_path, user=relay_user)
        if observatory_fn is query_relay_observatory_via_ssh
        else observatory_fn(relay_ip, ssh_key_path, known_hosts_path)
    )
    obs_entry = obs.get(f"foreign-out-{host_name}") or {}
    obs_alive = bool(obs_entry.get("alive", False))
    payload_ok, nbytes, err = (
        relay_payload_fn(
            relay_ip,
            target_ip,
            secrets_doc,
            ssh_key_path,
            known_hosts_path,
            user=relay_user,
            exit_port=exit_port,
        )
        if relay_payload_fn is verify_exit_payload_via_relay_ssh
        else relay_payload_fn(relay_ip, target_ip, secrets_doc, ssh_key_path, known_hosts_path)
    )

    if obs_alive and payload_ok:
        return False, (
            f"Aborting {slot} rotation: {host_name} ({target_ip}) passed both burstObservatory and >= 64 KB "
            f"Relay payload probe ({nbytes} bytes)."
        )
    return True, (
        f"Dual-vantage preflight confirmed {slot} degradation "
        f"(spain_tcp{exit_port}=UP, obs_alive={obs_alive}, relay_bytes={nbytes}, err={err!r})."
    )


def rotate_kamatera_slot(
    *,
    client: KamateraClient,
    host_name: str,
    old_ip: str,
    meta: dict[str, Any],
    ssh_pubkey: str,
    inv_path: Path,
    known_hosts_path: Path,
    secrets_doc: dict[str, Any],
    relay_ip: str,
    ssh_key_path: Path,
    ansible_dir: Path,
    relay_user: str = "operator",
    exit_port: int = 443,
    max_attempts: int = 3,
    screen_fn: Callable[[str], tuple[bool, str]] = screen_red_atlas,
    wait_ssh_fn: Callable[[str], None] = wait_for_ssh,
    pin_kh_fn: Callable[[Path, str], str] = pin_known_host,
    remove_kh_fn: Callable[[Path, str], None] = remove_known_host,
    ansible_fn: Callable[..., None] = run_ansible_playbook,
    verify_payload_fn: Callable[..., tuple[bool, int, str]] = verify_exit_payload_via_relay_ssh,
) -> tuple[str, dict[str, Any], str]:
    """Provision replacement Kamatera VM, screen + verify >= 64 KB, cutover, and terminate old VM."""
    datacenter = str(meta.get("datacenter", "EU"))
    image = str(meta.get("image", "EU:ubuntu_server_26.04_64-bit"))
    cpu = str(meta.get("cpu", "1B"))
    ram_mb = int(meta.get("ram_mb", 1024))
    disk_gb = int(meta.get("disk_gb", 20))
    billing_cycle = str(meta.get("billing_cycle", "hourly"))
    old_server_id = str(meta.get("server_id", "")).strip()
    orig_inv_text = inv_path.read_text(encoding="utf-8")

    stamp = utc_now().strftime("%Y%m%d%H%M%S")
    last_reason = "no attempts executed"

    for attempt in range(1, max_attempts + 1):
        cand_name = f"{host_name}-{stamp}-{attempt}"
        srv_id, _, cand_ip = client.create_server(
            name=cand_name,
            datacenter=datacenter,
            image=image,
            ssh_pubkey=ssh_pubkey,
            cpu=cpu,
            ram_mb=ram_mb,
            disk_gb=disk_gb,
            billing_cycle=billing_cycle,
        )
        print(f"[kamatera] attempt {attempt}/{max_attempts}: created {srv_id} ip={cand_ip}", flush=True)

        try:
            allowed, atlas_status = screen_fn(cand_ip)
            if not allowed:
                last_reason = f"Red Atlas rejected {cand_ip} (status={atlas_status})"
                print(f"[kamatera] {last_reason}; terminating {srv_id}...", flush=True)
                client.terminate_server(srv_id)
                continue

            wait_ssh_fn(cand_ip)
            pin_kh_fn(known_hosts_path, cand_ip)
            inv_path.write_text(update_inventory_host_ip(orig_inv_text, host_name, cand_ip), encoding="utf-8")

            inv_name = inv_path.name
            for pb in ("playbooks/bootstrap.yml", "playbooks/deploy/infra.yml", "playbooks/deploy/exit.yml", "playbooks/deploy/monitoring.yml"):
                ansible_fn(pb, inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path, limit=host_name)

            ok, nbytes, err = (
                verify_payload_fn(
                    relay_ip,
                    cand_ip,
                    secrets_doc,
                    ssh_key_path,
                    known_hosts_path,
                    user=relay_user,
                    exit_port=exit_port,
                )
                if verify_payload_fn is verify_exit_payload_via_relay_ssh
                else verify_payload_fn(relay_ip, cand_ip, secrets_doc, ssh_key_path, known_hosts_path)
            )
            if not ok:
                last_reason = f"Relay >= 64 KB probe failed through {cand_ip} (bytes={nbytes}, err={err})"
                print(f"[kamatera] {last_reason}; terminating {srv_id}...", flush=True)
                remove_kh_fn(known_hosts_path, cand_ip)
                inv_path.write_text(orig_inv_text, encoding="utf-8")
                client.terminate_server(srv_id)
                continue

            # Candidate passed all checks: switch relay + verify full fleet, then retire burned VM.
            ansible_fn("playbooks/deploy/relay.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path)
            ansible_fn("playbooks/deploy/verify.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path)
            remove_kh_fn(known_hosts_path, old_ip)
            if old_server_id and old_server_id != srv_id:
                client.terminate_server(old_server_id)

            new_meta = dict(meta)
            new_meta["host"] = host_name
            new_meta["provider"] = "kamatera"
            new_meta["server_id"] = srv_id
            return cand_ip, new_meta, f"atlas={atlas_status}, relay_bytes={nbytes}"
        except Exception:
            inv_path.write_text(orig_inv_text, encoding="utf-8")
            remove_kh_fn(known_hosts_path, cand_ip)
            client.terminate_server(srv_id)
            raise

    inv_path.write_text(orig_inv_text, encoding="utf-8")
    raise RuntimeError(f"Kamatera exit rotation exhausted {max_attempts} attempts: {last_reason}")


def rotate_hetzner_slot(
    *,
    client: HetznerClient,
    host_name: str,
    old_ip: str,
    meta: dict[str, Any],
    inv_path: Path,
    known_hosts_path: Path,
    secrets_doc: dict[str, Any],
    relay_ip: str,
    ssh_key_path: Path,
    ansible_dir: Path,
    relay_user: str = "operator",
    exit_port: int = 443,
    blocked_cidrs: list[str] | None = None,
    max_attempts: int = 3,
    screen_fn: Callable[[str], tuple[bool, str]] = screen_red_atlas,
    wait_ssh_fn: Callable[[str], None] = wait_for_ssh,
    migrate_kh_fn: Callable[[Path, str, str], None] = migrate_known_host,
    ansible_fn: Callable[..., None] = run_ansible_playbook,
    verify_payload_fn: Callable[..., tuple[bool, int, str]] = verify_exit_payload_via_relay_ssh,
) -> tuple[str, dict[str, Any], str]:
    """Swap Hetzner Primary IPv4 in place, with automatic rollback to original IP on 3 failures."""
    server_id = meta.get("server_id")
    if not server_id:
        raise ValueError("state/production.yml exits.*.server_id is required for Hetzner rotation")
    srv_info = client.get_server(server_id)
    location = str(
        meta.get("location")
        or ((srv_info.get("location") or {}).get("name") or "")
        or meta.get("datacenter")
        or ((srv_info.get("datacenter") or {}).get("name") or "")
    ).strip()
    old_ip_id = int(meta.get("primary_ip_id") or (((srv_info.get("public_net") or {}).get("ipv4") or {}).get("id") or 0))
    if not location or not old_ip_id:
        raise RuntimeError(f"Could not determine Hetzner location ({location!r}) or old primary_ip_id ({old_ip_id!r})")

    orig_inv_text = inv_path.read_text(encoding="utf-8")
    current_assigned_id: int | None = old_ip_id
    current_ip_str = old_ip
    last_reason = "no attempts executed"
    stamp = utc_now().strftime("%Y%m%d%H%M%S")

    client.poweroff_server(server_id)
    if current_assigned_id == old_ip_id:
        client.unassign_primary_ip(old_ip_id)
        current_assigned_id = None

    active_blocked_cidrs = [str(c).strip() for c in (blocked_cidrs or []) if str(c).strip()]
    deferred_delete_ids: list[int] = []

    def _flush_deferred_deletes() -> None:
        first_err: Exception | None = None
        while deferred_delete_ids:
            pip_id = deferred_delete_ids.pop(0)
            try:
                client.delete_primary_ip(pip_id)
            except Exception as exc:
                if first_err is None:
                    first_err = exc
        if first_err is not None:
            raise first_err

    try:
        for attempt in range(1, max_attempts + 1):
            cand_id, cand_ip = client.create_primary_ip(location=location, name=f"{host_name}-{stamp}-{attempt}")
            print(f"[hetzner] attempt {attempt}/{max_attempts}: allocated primary_ip id={cand_id} ip={cand_ip}", flush=True)

            if cand_ip == old_ip:
                last_reason = f"Hetzner reallocated burned IP {cand_ip}"
                print(f"[hetzner] {last_reason}; holding IP {cand_id} until loop ends...", flush=True)
                deferred_delete_ids.append(cand_id)
                continue

            is_blocked_cidr, matched_cidr = is_ip_in_blocked_cidrs(cand_ip, active_blocked_cidrs)
            if is_blocked_cidr:
                last_reason = f"Blocked CIDR {matched_cidr} rejected {cand_ip}"
                print(f"[hetzner] {last_reason}; holding IP {cand_id} until loop ends...", flush=True)
                deferred_delete_ids.append(cand_id)
                continue

            allowed, atlas_status = screen_fn(cand_ip)
            if not allowed:
                last_reason = f"Red Atlas rejected {cand_ip} (status={atlas_status})"
                print(f"[hetzner] {last_reason}; holding IP {cand_id} until loop ends...", flush=True)
                deferred_delete_ids.append(cand_id)
                continue

            client.assign_primary_ip(cand_id, server_id)
            current_assigned_id = cand_id
            client.poweron_server(server_id)
            wait_ssh_fn(cand_ip)

            migrate_kh_fn(known_hosts_path, current_ip_str, cand_ip)
            current_ip_str = cand_ip
            inv_path.write_text(update_inventory_host_ip(orig_inv_text, host_name, cand_ip), encoding="utf-8")

            ok, nbytes, err = (
                verify_payload_fn(
                    relay_ip,
                    cand_ip,
                    secrets_doc,
                    ssh_key_path,
                    known_hosts_path,
                    user=relay_user,
                    exit_port=exit_port,
                )
                if verify_payload_fn is verify_exit_payload_via_relay_ssh
                else verify_payload_fn(relay_ip, cand_ip, secrets_doc, ssh_key_path, known_hosts_path)
            )
            if not ok:
                last_reason = f"Relay >= 64 KB probe failed through {cand_ip} (bytes={nbytes}, err={err})"
                print(f"[hetzner] {last_reason}; unassigning and holding {cand_id} until loop ends...", flush=True)
                client.poweroff_server(server_id)
                client.unassign_primary_ip(cand_id)
                current_assigned_id = None
                deferred_delete_ids.append(cand_id)
                continue

            inv_name = inv_path.name
            ansible_fn("playbooks/deploy/infra.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path, limit=host_name)
            ansible_fn("playbooks/deploy/monitoring.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path, limit=host_name)
            ansible_fn("playbooks/deploy/relay.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path)
            ansible_fn("playbooks/deploy/verify.yml", inv_name, ansible_dir=ansible_dir, known_hosts_path=known_hosts_path)

            deferred_delete_ids.append(old_ip_id)
            _flush_deferred_deletes()
            new_meta = dict(meta)
            new_meta["host"] = host_name
            new_meta["provider"] = "hetzner"
            new_meta["server_id"] = server_id
            new_meta["location"] = location
            new_meta.pop("datacenter", None)
            new_meta["primary_ip_id"] = cand_id
            return cand_ip, new_meta, f"atlas={atlas_status}, relay_bytes={nbytes}"
    except Exception:
        _rollback_hetzner(
            client=client,
            server_id=server_id,
            old_ip_id=old_ip_id,
            old_ip=old_ip,
            current_assigned_id=current_assigned_id,
            current_ip_str=current_ip_str,
            orig_inv_text=orig_inv_text,
            inv_path=inv_path,
            known_hosts_path=known_hosts_path,
            migrate_kh_fn=migrate_kh_fn,
        )
        _flush_deferred_deletes()
        raise

    # All attempts exhausted cleanly: roll back to original Primary IP and restore power.
    _rollback_hetzner(
        client=client,
        server_id=server_id,
        old_ip_id=old_ip_id,
        old_ip=old_ip,
        current_assigned_id=current_assigned_id,
        current_ip_str=current_ip_str,
        orig_inv_text=orig_inv_text,
        inv_path=inv_path,
        known_hosts_path=known_hosts_path,
        migrate_kh_fn=migrate_kh_fn,
    )
    _flush_deferred_deletes()
    raise RuntimeError(f"Hetzner IP swap exhausted {max_attempts} attempts (rolled back to {old_ip}): {last_reason}")


def _rollback_hetzner(
    *,
    client: HetznerClient,
    server_id: int | str,
    old_ip_id: int,
    old_ip: str,
    current_assigned_id: int | None,
    current_ip_str: str,
    orig_inv_text: str,
    inv_path: Path,
    known_hosts_path: Path,
    migrate_kh_fn: Callable[[Path, str, str], None],
) -> None:
    if current_assigned_id is not None and current_assigned_id != old_ip_id:
        srv = client.get_server(server_id)
        if str(srv.get("status", "")).lower() != "off":
            client.poweroff_server(server_id)
        client.unassign_primary_ip(current_assigned_id)
        client.delete_primary_ip(current_assigned_id)
        current_assigned_id = None
    if current_assigned_id is None:
        client.assign_primary_ip(old_ip_id, server_id)
    srv_after = client.get_server(server_id)
    if str(srv_after.get("status", "")).lower() == "off":
        client.poweron_server(server_id)
    if current_ip_str != old_ip:
        migrate_kh_fn(known_hosts_path, current_ip_str, old_ip)
    inv_path.write_text(orig_inv_text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Approval-gated exit rotation orchestrator")
    parser.add_argument("--slot", required=True, choices=["kamatera", "hetzner"])
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--secrets", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--known-hosts", required=True, type=Path)
    parser.add_argument("--nodes-json", required=True, type=Path)
    parser.add_argument("--ssh-key", required=True, type=Path)
    parser.add_argument("--ssh-pubkey", required=True, type=Path)
    parser.add_argument("--ansible-dir", required=True, type=Path)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--cooldown-hours", type=int, default=6)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force-skip-preflight", action="store_true")
    args = parser.parse_args(argv)

    state = load_state(args.state)
    allowed_cd, rem_secs = check_cooldown(state, args.slot, cooldown_hours=args.cooldown_hours)
    if not allowed_cd and not args.dry_run:
        print(f"Cooldown active for {args.slot}: retry in {rem_secs}s", file=sys.stderr)
        return 1

    inv_text = args.inventory.read_text(encoding="utf-8")
    sections = parse_inventory_hosts(inv_text)
    relay_hosts = sections.get("relay") or []
    exit_hosts = sections.get("exit") or []
    if not relay_hosts or not exit_hosts:
        print("Inventory must contain [relay] and [exit] hosts", file=sys.stderr)
        return 1

    relay_ip = str(relay_hosts[0]["vars"]["ansible_host"]).strip()
    relay_user = resolve_ssh_user(inv_text, relay_hosts[0]["name"])
    host_name, slot_meta = _find_slot_meta(state, args.slot, exit_hosts)
    old_ip = next((str(h["vars"]["ansible_host"]).strip() for h in exit_hosts if h["name"] == host_name), "")
    secrets_doc = yaml.safe_load(args.secrets.read_text(encoding="utf-8")) or {}
    exit_port = load_exit_relay_link_port(args.ansible_dir)
    blocked_cidrs = [str(c).strip() for c in (slot_meta.get("blocked_cidrs") or []) if str(c).strip()]

    preflight_msg = "Preflight skipped (--force-skip-preflight)."
    if not args.force_skip_preflight:
        ok, preflight_msg = run_preflight(
            slot=args.slot,
            host_name=host_name,
            target_ip=old_ip,
            relay_ip=relay_ip,
            secrets_doc=secrets_doc,
            ssh_key_path=args.ssh_key,
            known_hosts_path=args.known_hosts,
            relay_user=relay_user,
            exit_port=exit_port,
        )
        print(preflight_msg, flush=True)
        if not ok and not args.dry_run:
            return 1

    if args.dry_run:
        print(
            f"[dry-run] Would rotate exit slot={args.slot} host={host_name} old_ip={old_ip} "
            f"exit_port={exit_port} blocked_cidrs={blocked_cidrs} "
            f"(cooldown_ok={allowed_cd}, rem={rem_secs}s, max_attempts={args.max_attempts})."
        )
        return 0

    try:
        if args.slot == "kamatera":
            cid = os.environ.get("KAMATERA_API_CLIENT_ID", "").strip()
            csec = os.environ.get("KAMATERA_API_SECRET", "").strip()
            if not cid or not csec:
                raise RuntimeError("Missing KAMATERA_API_CLIENT_ID / KAMATERA_API_SECRET")
            kclient = KamateraClient(cid, csec)
            new_ip, new_meta, details = rotate_kamatera_slot(
                client=kclient,
                host_name=host_name,
                old_ip=old_ip,
                meta=slot_meta,
                ssh_pubkey=args.ssh_pubkey.read_text(encoding="utf-8"),
                inv_path=args.inventory,
                known_hosts_path=args.known_hosts,
                secrets_doc=secrets_doc,
                relay_ip=relay_ip,
                ssh_key_path=args.ssh_key,
                ansible_dir=args.ansible_dir,
                relay_user=relay_user,
                exit_port=exit_port,
                max_attempts=args.max_attempts,
            )
        else:
            htok = os.environ.get("HETZNER_TOKEN", "").strip()
            if not htok:
                raise RuntimeError("Missing HETZNER_TOKEN")
            hclient = HetznerClient(htok)
            new_ip, new_meta, details = rotate_hetzner_slot(
                client=hclient,
                host_name=host_name,
                old_ip=old_ip,
                meta=slot_meta,
                inv_path=args.inventory,
                known_hosts_path=args.known_hosts,
                secrets_doc=secrets_doc,
                relay_ip=relay_ip,
                ssh_key_path=args.ssh_key,
                ansible_dir=args.ansible_dir,
                relay_user=relay_user,
                exit_port=exit_port,
                blocked_cidrs=blocked_cidrs,
                max_attempts=args.max_attempts,
            )
    except Exception as exc:
        msg = f"[VPN Exit Rotation FAILED] slot={args.slot} host={host_name} old_ip={old_ip}: {exc}"
        print(msg, file=sys.stderr, flush=True)
        notify_telegram(os.environ.get("VPN_TELEGRAM_BOT_TOKEN", ""), os.environ.get("VPN_TELEGRAM_CHAT_ID", ""), msg)
        return 1

    _set_slot_meta(state, args.slot, host_name, new_meta)
    state.setdefault("cooldowns", {})[args.slot] = format_iso_utc(utc_now())
    save_state(args.state, state)

    new_inv_text = args.inventory.read_text(encoding="utf-8")
    nodes = build_nodes_json(new_inv_text, secrets_doc, state, exit_port=exit_port)
    args.nodes_json.write_text(json.dumps(nodes, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    summary = f"[VPN Exit Rotation OK] slot={args.slot} host={host_name}: {old_ip} -> {new_ip} ({details})"
    print(summary, flush=True)
    notify_telegram(os.environ.get("VPN_TELEGRAM_BOT_TOKEN", ""), os.environ.get("VPN_TELEGRAM_CHAT_ID", ""), summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
