from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.rotation import common, hetzner, kamatera, rotate_exit


SAMPLE_DUAL_INVENTORY = """[relay]
relay-node ansible_host=203.0.113.10

[exit]
exit-kamatera ansible_host=192.0.2.137
exit-hetzner ansible_host=203.0.113.226

[subscriptions]
subscriptions-node ansible_host=203.0.113.20 subscription_domain=sub.example.invalid

[all:vars]
ansible_user=operator
"""

SAMPLE_SINGLE_INVENTORY = """[relay]
relay-node ansible_host=203.0.113.10

[exit]
exit-kamatera ansible_host=192.0.2.137

[all:vars]
ansible_user=operator
"""

SAMPLE_SECRETS = {
    "secrets": {
        "relay": {
            "xray": {
                "reality": {"public_key": "relay-pub", "short_ids": ["11223344", "55667788"]},
                "mldsa65": {"verify": "relay-mldsa"},
            },
            "hysteria": {"cert_hash": "aa" * 32},
        },
        "exit": {
            "xray": {
                "reality": {"public_key": "exit-pub", "short_ids": ["aabbccdd"]},
                "mldsa65": {"verify": "exit-mldsa"},
            }
        },
        "links": {"relay_to_exit": {"id": "019d0000-0000-7000-8000-000000000001"}},
    }
}


class RotationTests(unittest.TestCase):
    def test_build_nodes_json_dual_and_single_exit(self) -> None:
        nodes = common.build_nodes_json(SAMPLE_DUAL_INVENTORY, SAMPLE_SECRETS, {}, exit_port=41827)
        self.assertEqual(nodes["relay"]["ip"], "203.0.113.10")
        self.assertEqual(nodes["relay"]["hysteria_cert_hash"], "aa" * 32)
        self.assertEqual(nodes["exit_tls"]["mldsa65_verify"], "exit-mldsa")
        self.assertEqual(nodes["exit_tls"]["port"], 41827)
        self.assertEqual(nodes["exits"]["primary"]["provider"], "kamatera")
        self.assertEqual(nodes["exits"]["secondary"]["provider"], "hetzner")
        self.assertEqual(nodes["subscriptions"]["health_url"], "https://sub.example.invalid/health")

        single_nodes = common.build_nodes_json(SAMPLE_SINGLE_INVENTORY, SAMPLE_SECRETS, {})
        self.assertEqual(list(single_nodes["exits"].keys()), ["primary"])
        self.assertNotIn("subscriptions", single_nodes)

    def test_find_slot_meta_resolves_missing_host_from_inventory(self) -> None:
        inv_exits = common.parse_inventory_hosts(SAMPLE_DUAL_INVENTORY)["exit"]
        state = {"exits": {"primary": {"provider": "kamatera"}, "secondary": {"provider": "hetzner"}}}
        host, meta = rotate_exit._find_slot_meta(state, "kamatera", inv_exits)
        self.assertEqual(host, "exit-kamatera")
        self.assertEqual(meta["host"], "exit-kamatera")
        self.assertEqual(meta["provider"], "kamatera")

    def test_resolve_ssh_user_precedence(self) -> None:
        inv = """[relay]
relay-node ansible_host=1.2.3.4

[exit]
exit-a ansible_host=2.2.2.2 ansible_user=custom_exit
exit-b ansible_host=3.3.3.3

[exit:vars]
ansible_user=group_exit

[all:vars]
ansible_user=ops
"""
        self.assertEqual(common.resolve_ssh_user(inv, "relay-node"), "ops")
        self.assertEqual(common.resolve_ssh_user(inv, "exit-a"), "custom_exit")
        self.assertEqual(common.resolve_ssh_user(inv, "exit-b"), "group_exit")
        self.assertEqual(common.resolve_ssh_user("[relay]\nr1 ansible_host=1.2.3.4\n", "r1"), "operator")

    def test_update_inventory_host_ip_preserves_vars_and_comments(self) -> None:
        updated = common.update_inventory_host_ip(SAMPLE_DUAL_INVENTORY, "exit-kamatera", "192.0.2.199")
        self.assertIn("exit-kamatera ansible_host=192.0.2.199", updated)
        self.assertIn("subscription_domain=sub.example.invalid", updated)
        self.assertIn("exit-hetzner ansible_host=203.0.113.226", updated)

    def test_check_cooldown_enforces_six_hours(self) -> None:
        now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
        state = {"cooldowns": {"kamatera": common.format_iso_utc(now - timedelta(hours=2))}}
        allowed, rem = common.check_cooldown(state, "kamatera", cooldown_hours=6, now=now)
        self.assertFalse(allowed)
        self.assertEqual(rem, 4 * 3600)

        allowed2, rem2 = common.check_cooldown(state, "hetzner", cooldown_hours=6, now=now)
        self.assertTrue(allowed2)
        self.assertEqual(rem2, 0)

    def test_screen_red_atlas_allows_unknown_and_rejects_mixed_blocked(self) -> None:
        import io

        class FakeResp(io.BytesIO):
            def __enter__(self) -> "FakeResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        def mk_opener(payload: dict[str, Any]):
            return lambda req, timeout=15.0: FakeResp(json.dumps(payload).encode("utf-8"))

        self.assertEqual(common.screen_red_atlas("1.2.3.4", opener=mk_opener({"known": False, "subnet": None})), (True, "unknown"))
        self.assertEqual(
            common.screen_red_atlas("1.2.3.4", opener=mk_opener({"known": True, "subnet": {"status": "open"}})),
            (True, "open"),
        )
        self.assertEqual(
            common.screen_red_atlas(
                "1.2.3.4", opener=mk_opener({"known": True, "subnet": {"status": ""}, "full": {"state": "open"}})
            ),
            (True, "open"),
        )
        self.assertEqual(
            common.screen_red_atlas("1.2.3.4", opener=mk_opener({"known": True, "subnet": {"status": "mixed"}})),
            (False, "mixed"),
        )
        self.assertEqual(
            common.screen_red_atlas("1.2.3.4", opener=mk_opener({"known": True, "subnet": {"status": "blocked"}})),
            (False, "blocked"),
        )

    def test_migrate_known_host_replaces_ip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kh = Path(tmp) / "known_hosts"
            kh.write_text("203.0.113.226 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey\n", encoding="utf-8")
            common.migrate_known_host(kh, "203.0.113.226", "203.0.113.250")
            content = kh.read_text(encoding="utf-8")
            self.assertNotIn("203.0.113.226", content)
            self.assertIn("203.0.113.250 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey", content)
            common.migrate_known_host(kh, "203.0.113.250", "203.0.113.250")
            self.assertIn("203.0.113.250 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey", kh.read_text(encoding="utf-8"))

    def test_rotate_kamatera_rejects_mixed_terminates_and_cuts_over(self) -> None:
        class FakeKamatera(kamatera.KamateraClient):
            def __init__(self) -> None:
                super().__init__("cid", "csec")
                self.created: list[str] = []
                self.terminated: list[str] = []
                self._ips = ["192.0.2.101", "192.0.2.102"]

            def create_server(self, **kwargs: Any) -> tuple[str, str, str]:
                idx = len(self.created) + 1
                sid = f"srv-new-{idx}"
                ip = self._ips[idx - 1]
                self.created.append(sid)
                return sid, kwargs["name"], ip

            def terminate_server(self, server_id: str) -> None:
                self.terminated.append(server_id)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            inv = t / "inventory_pro.ini"
            inv.write_text(SAMPLE_DUAL_INVENTORY, encoding="utf-8")
            kh = t / "known_hosts"
            kh.write_text("192.0.2.137 ssh-ed25519 OLDKEY\n", encoding="utf-8")

            client = FakeKamatera()
            playbooks_run: list[str] = []

            def fake_screen(ip: str) -> tuple[bool, str]:
                return (False, "mixed") if ip == "192.0.2.101" else (True, "unknown")

            new_ip, new_meta, details = rotate_exit.rotate_kamatera_slot(
                client=client,
                host_name="exit-kamatera",
                old_ip="192.0.2.137",
                meta={"host": "exit-kamatera", "provider": "kamatera", "server_id": "srv-old"},
                ssh_pubkey="ssh-ed25519 AAAA",
                inv_path=inv,
                known_hosts_path=kh,
                secrets_doc=SAMPLE_SECRETS,
                relay_ip="203.0.113.10",
                ssh_key_path=t / "vpn",
                ansible_dir=t,
                max_attempts=3,
                screen_fn=fake_screen,
                wait_ssh_fn=lambda ip: None,
                pin_kh_fn=lambda p, ip: p.write_text(p.read_text() + f"{ip} ssh-ed25519 NEWKEY\n") or "",
                ansible_fn=lambda pb, inv_name, **kw: playbooks_run.append(pb),
                verify_payload_fn=lambda r, c, s, k, khp: (True, 65536, ""),
            )

            self.assertEqual(new_ip, "192.0.2.102")
            self.assertEqual(new_meta["server_id"], "srv-new-2")
            self.assertIn("atlas=unknown", details)
            self.assertEqual(client.terminated, ["srv-new-1", "srv-old"])
            self.assertIn("playbooks/deploy/infra.yml", playbooks_run)
            self.assertIn("playbooks/deploy/relay.yml", playbooks_run)
            self.assertIn("exit-kamatera ansible_host=192.0.2.102", inv.read_text(encoding="utf-8"))
            self.assertNotIn("192.0.2.137", kh.read_text(encoding="utf-8"))
            self.assertIn("192.0.2.102", kh.read_text(encoding="utf-8"))

    def test_rotate_hetzner_rollback_on_three_failures(self) -> None:
        class FakeHetzner(hetzner.HetznerClient):
            def __init__(self) -> None:
                super().__init__("htok")
                self.status = "running"
                self.assigned_ip_id: int | None = 100
                self.deleted_ips: list[int] = []
                self.next_id = 200
                self.actions: list[str] = []

            def get_server(self, server_id: int | str) -> dict[str, Any]:
                return {
                    "id": server_id,
                    "status": self.status,
                    "location": {"name": "hel1"},
                    "public_net": {"ipv4": {"id": self.assigned_ip_id}},
                }

            def poweroff_server(self, server_id: int | str) -> None:
                self.status = "off"
                self.actions.append("poweroff")

            def poweron_server(self, server_id: int | str) -> None:
                self.status = "running"
                self.actions.append("poweron")

            def create_primary_ip(self, *, location: str, name: str) -> tuple[int, str]:
                assert location == "hel1"
                self.next_id += 1
                self.actions.append(f"create:{self.next_id}")
                return self.next_id, f"203.0.113.{self.next_id - 190}"

            def unassign_primary_ip(self, primary_ip_id: int) -> None:
                self.assigned_ip_id = None
                self.actions.append(f"unassign:{primary_ip_id}")

            def assign_primary_ip(self, primary_ip_id: int, server_id: int | str) -> None:
                self.assigned_ip_id = primary_ip_id
                self.actions.append(f"assign:{primary_ip_id}")

            def delete_primary_ip(self, primary_ip_id: int) -> None:
                self.deleted_ips.append(primary_ip_id)
                self.actions.append(f"delete:{primary_ip_id}")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            inv = t / "inventory_pro.ini"
            inv.write_text(SAMPLE_DUAL_INVENTORY, encoding="utf-8")
            kh = t / "known_hosts"
            kh.write_text("203.0.113.226 ssh-ed25519 HETZKEY\n", encoding="utf-8")

            client = FakeHetzner()
            with self.assertRaises(RuntimeError):
                rotate_exit.rotate_hetzner_slot(
                    client=client,
                    host_name="exit-hetzner",
                    old_ip="203.0.113.226",
                    meta={"host": "exit-hetzner", "provider": "hetzner", "server_id": 42, "primary_ip_id": 100},
                    inv_path=inv,
                    known_hosts_path=kh,
                    secrets_doc=SAMPLE_SECRETS,
                    relay_ip="203.0.113.10",
                    ssh_key_path=t / "vpn",
                    ansible_dir=t,
                    max_attempts=3,
                    screen_fn=lambda ip: (True, "open"),
                    wait_ssh_fn=lambda ip: None,
                    verify_payload_fn=lambda r, c, s, k, khp: (False, 16384, "stalled at 16KB"),
                )

            self.assertEqual(client.assigned_ip_id, 100)
            self.assertEqual(client.status, "running")
            self.assertEqual(client.deleted_ips, [201, 202, 203])
            # Rejected candidate IPs must be held until after the loop completes so Hetzner does not reallocate them.
            self.assertLess(client.actions.index("create:203"), client.actions.index("delete:201"))
            self.assertIn("203.0.113.226 ssh-ed25519 HETZKEY", kh.read_text(encoding="utf-8"))
            self.assertIn("exit-hetzner ansible_host=203.0.113.226", inv.read_text(encoding="utf-8"))

    def test_is_ip_in_blocked_cidrs_and_load_exit_port(self) -> None:
        self.assertEqual(common.is_ip_in_blocked_cidrs("198.51.100.240", ["198.51.100.0/24"]), (True, "198.51.100.0/24"))
        self.assertEqual(common.is_ip_in_blocked_cidrs("192.0.2.42", ["198.51.100.0/24"]), (False, ""))
        self.assertEqual(common.is_ip_in_blocked_cidrs("198.51.100.240", []), (False, ""))

        ansible_dir = Path(__file__).resolve().parents[1] / "ansible"
        self.assertEqual(common.load_exit_relay_link_port(ansible_dir), 443)

    def test_rotate_hetzner_rejects_old_ip_and_blocked_cidr(self) -> None:
        class FakeHetzner(hetzner.HetznerClient):
            def __init__(self) -> None:
                super().__init__("htok")
                self.status = "running"
                self.assigned_ip_id: int | None = 100
                self.deleted_ips: list[int] = []
                self.powered_on_count = 0
                self._cands = [(201, "198.51.100.240"), (202, "198.51.100.10"), (203, "192.0.2.99")]
                self._idx = 0

            def get_server(self, server_id: int | str) -> dict[str, Any]:
                return {
                    "id": server_id,
                    "status": self.status,
                    "location": {"name": "hel1"},
                    "public_net": {"ipv4": {"id": self.assigned_ip_id}},
                }

            def poweroff_server(self, server_id: int | str) -> None:
                self.status = "off"

            def poweron_server(self, server_id: int | str) -> None:
                self.status = "running"
                self.powered_on_count += 1

            def create_primary_ip(self, *, location: str, name: str) -> tuple[int, str]:
                item = self._cands[self._idx]
                self._idx += 1
                return item

            def unassign_primary_ip(self, primary_ip_id: int) -> None:
                self.assigned_ip_id = None

            def assign_primary_ip(self, primary_ip_id: int, server_id: int | str) -> None:
                self.assigned_ip_id = primary_ip_id

            def delete_primary_ip(self, primary_ip_id: int) -> None:
                self.deleted_ips.append(primary_ip_id)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            inv = t / "inventory_pro.ini"
            inv.write_text(SAMPLE_DUAL_INVENTORY.replace("203.0.113.226", "198.51.100.240"), encoding="utf-8")
            kh = t / "known_hosts"
            kh.write_text("198.51.100.240 ssh-ed25519 HETZKEY\n", encoding="utf-8")

            client = FakeHetzner()
            screened: list[str] = []
            new_ip, new_meta, _ = rotate_exit.rotate_hetzner_slot(
                client=client,
                host_name="exit-hetzner",
                old_ip="198.51.100.240",
                meta={
                    "host": "exit-hetzner",
                    "provider": "hetzner",
                    "server_id": 42,
                    "primary_ip_id": 100,
                    "blocked_cidrs": ["198.51.100.0/24"],
                },
                inv_path=inv,
                known_hosts_path=kh,
                secrets_doc=SAMPLE_SECRETS,
                relay_ip="203.0.113.10",
                ssh_key_path=t / "vpn",
                ansible_dir=t,
                exit_port=41827,
                blocked_cidrs=["198.51.100.0/24"],
                max_attempts=3,
                screen_fn=lambda ip: screened.append(ip) or (True, "unknown"),
                wait_ssh_fn=lambda ip: None,
                ansible_fn=lambda pb, inv_name, **kw: None,
                verify_payload_fn=lambda r, c, s, k, khp: (True, 65536, ""),
            )

            self.assertEqual(new_ip, "192.0.2.99")
            self.assertEqual(new_meta["primary_ip_id"], 203)
            self.assertEqual(new_meta["blocked_cidrs"], ["198.51.100.0/24"])
            self.assertEqual(screened, ["192.0.2.99"])
            self.assertEqual(client.powered_on_count, 1)
            self.assertEqual(client.deleted_ips, [201, 202, 100])


if __name__ == "__main__":
    unittest.main()
