import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import xray_client_sync as sync  # noqa: E402


def sample_config() -> dict:
    return {
        "api": {"tag": "api", "services": ["StatsService", "HandlerService"], "listen": "127.0.0.1:10085"},
        "inbounds": [
            {
                "tag": "client-in",
                "port": 443,
                "protocol": "vless",
                "settings": {
                    "clients": [
                        {"id": "00000000-0000-7000-8000-000000000001", "email": "alice"},
                        {"id": "00000000-0000-7000-8000-000000000099", "email": "homelab-monitor"},
                    ],
                    "decryption": "none",
                },
            },
            {
                "tag": "hy2-in",
                "port": 443,
                "protocol": "hysteria",
                "settings": {
                    "version": 2,
                    "clients": [
                        {"auth": "aaa111", "email": "alice"},
                    ],
                },
            },
        ],
        "outbounds": [
            {
                "tag": "foreign-out-primary",
                "streamSettings": {"xhttpSettings": {"extra": {"xmux": {"maxConcurrency": "16-32"}}}},
            }
        ],
    }


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestXrayClientSyncUnit(unittest.TestCase):
    def test_find_drift_paths_allows_client_only_changes(self):
        live = sample_config()
        cand = copy.deepcopy(live)
        cand["inbounds"][0]["settings"]["clients"].append(
            {"id": "00000000-0000-7000-8000-000000000002", "email": "bob"}
        )
        cand["inbounds"][1]["settings"]["clients"].append({"auth": "bbb222", "email": "bob"})
        self.assertEqual(sync.find_drift_paths(live, cand), [])

    def test_find_drift_paths_rejects_structural_changes(self):
        live = sample_config()
        cand = copy.deepcopy(live)
        cand["outbounds"][0]["streamSettings"]["xhttpSettings"]["extra"]["xmux"]["maxConcurrency"] = "8-16"
        self.assertEqual(sync.find_drift_paths(live, cand), ["outbounds"])

        cand2 = copy.deepcopy(live)
        cand2["api"]["services"] = ["StatsService"]
        self.assertEqual(sync.find_drift_paths(live, cand2), ["api"])

    def test_compute_sync_plan_operations(self):
        desired = {"alice": "new-id", "bob": "bob-id", "homelab-monitor": "mon-id"}
        live = {
            "alice": ["old-id"],
            "charlie": ["old-charlie"],
            "homelab-monitor": ["mon-id"],
        }
        plan = sync.compute_sync_plan(desired, live, protected_emails={"homelab-monitor"})
        self.assertEqual(plan, {"remove": ["charlie"], "rotate": ["alice"], "add": ["bob"]})

    def test_compute_sync_plan_protects_monitor_and_detects_duplicate_live_auth(self):
        desired = {"alice": "aaa2"}
        live = {
            "alice": ["aaa1", "aaa2"],
            "homelab-monitor": ["mon-id"],
        }
        plan = sync.compute_sync_plan(desired, live, protected_emails={"homelab-monitor"})
        self.assertEqual(plan, {"remove": [], "rotate": ["alice"], "add": []})

    def test_extract_desired_users_validation(self):
        cfg = sample_config()
        cfg["inbounds"][0]["settings"]["clients"][0]["email"] = ""
        with self.assertRaisesRegex(ValueError, "non-empty email"):
            sync.extract_desired_users(cfg, monitor_email="homelab-monitor")

        cfg2 = sample_config()
        cfg2["inbounds"][1]["settings"]["clients"].append({"auth": "mon", "email": "homelab-monitor"})
        with self.assertRaisesRegex(ValueError, "Reserved monitor email"):
            sync.extract_desired_users(cfg2, monitor_email="homelab-monitor")

        cfg3 = sample_config()
        cfg3["inbounds"][0]["settings"]["clients"] = cfg3["inbounds"][0]["settings"]["clients"][:1]
        with self.assertRaisesRegex(ValueError, "Expected monitor email"):
            sync.extract_desired_users(cfg3, monitor_email="homelab-monitor")

    def test_build_adu_payload_includes_port_and_protocol_settings(self):
        vless_payload = sync.build_adu_payload(
            "client-in", {"protocol": "vless", "port": 443}, {"bob": "uuid-bob"}, ["bob"]
        )
        self.assertEqual(vless_payload["inbounds"][0]["port"], 443)
        self.assertEqual(vless_payload["inbounds"][0]["settings"]["decryption"], "none")
        self.assertEqual(vless_payload["inbounds"][0]["settings"]["clients"], [{"id": "uuid-bob", "email": "bob"}])

        hy2_payload = sync.build_adu_payload(
            "hy2-in", {"protocol": "hysteria", "port": 8443}, {"bob": "auth-bob"}, ["bob"]
        )
        self.assertEqual(hy2_payload["inbounds"][0]["port"], 8443)
        self.assertEqual(hy2_payload["inbounds"][0]["settings"]["version"], 2)
        self.assertEqual(hy2_payload["inbounds"][0]["settings"]["clients"], [{"auth": "auth-bob", "email": "bob"}])

    def test_parse_live_users_handles_empty_response(self):
        self.assertEqual(sync.parse_live_users("{}", "hy2-in"), {})


@unittest.skipUnless(shutil.which("xray") and shutil.which("openssl"), "xray and openssl required")
class TestXrayClientSyncLive(unittest.TestCase):
    def test_live_add_noop_rotate_remove_without_restart(self):
        xray_bin = shutil.which("xray")
        with tempfile.TemporaryDirectory() as tmpdir:
            cert = os.path.join(tmpdir, "cert.pem")
            key = os.path.join(tmpdir, "key.pem")
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-keyout", key, "-out", cert, "-days", "1", "-nodes",
                    "-subj", "/CN=localhost",
                ],
                check=True,
                stderr=subprocess.DEVNULL,
            )
            api_port = free_port()
            vless_port = free_port()
            hy2_port = free_port()
            server = f"127.0.0.1:{api_port}"

            base_cfg = {
                "api": {"tag": "api", "services": ["StatsService", "HandlerService"], "listen": server},
                "stats": {},
                "inbounds": [
                    {
                        "tag": "client-in",
                        "listen": "127.0.0.1",
                        "port": vless_port,
                        "protocol": "vless",
                        "settings": {
                            "clients": [
                                {"id": "00000000-0000-7000-8000-000000000001", "email": "alice"},
                                {"id": "00000000-0000-7000-8000-000000000099", "email": "homelab-monitor"},
                            ],
                            "decryption": "none",
                        },
                        "streamSettings": {"network": "tcp"},
                    },
                    {
                        "tag": "hy2-in",
                        "listen": "127.0.0.1",
                        "port": hy2_port,
                        "protocol": "hysteria",
                        "settings": {
                            "version": 2,
                            "clients": [{"auth": "aaa111", "email": "alice"}],
                        },
                        "streamSettings": {
                            "network": "hysteria",
                            "security": "tls",
                            "tlsSettings": {
                                "serverName": "localhost",
                                "alpn": ["h3"],
                                "certificates": [{"certificateFile": cert, "keyFile": key}],
                            },
                            "hysteriaSettings": {"version": 2},
                        },
                    },
                ],
                "outbounds": [{"tag": "direct", "protocol": "freedom"}],
            }
            cfg_path = os.path.join(tmpdir, "cfg.json")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump(base_cfg, fh)

            proc = subprocess.Popen([xray_bin, "run", "-c", cfg_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                pid_before = proc.pid
                for _ in range(30):
                    try:
                        sync.query_live_users(xray_bin, server, "client-in")
                        break
                    except RuntimeError:
                        time.sleep(0.1)
                else:
                    self.fail("Xray API did not become ready in time.")

                # 1. Add bob
                cfg_add = copy.deepcopy(base_cfg)
                cfg_add["inbounds"][0]["settings"]["clients"].append(
                    {"id": "00000000-0000-7000-8000-000000000002", "email": "bob"}
                )
                cfg_add["inbounds"][1]["settings"]["clients"].append({"auth": "bbb222", "email": "bob"})
                changed, plans = sync.apply_sync(
                    cfg_add, xray_bin=xray_bin, server=server, monitor_email="homelab-monitor", apply=True
                )
                self.assertTrue(changed)
                self.assertEqual(plans["client-in"]["add"], ["bob"])
                self.assertEqual(plans["hy2-in"]["add"], ["bob"])

                # 2. Idempotent no-op
                changed, plans = sync.apply_sync(
                    cfg_add, xray_bin=xray_bin, server=server, monitor_email="homelab-monitor", apply=True
                )
                self.assertFalse(changed)

                # 3. Rotate bob credentials on both inbounds
                cfg_rot = copy.deepcopy(cfg_add)
                cfg_rot["inbounds"][0]["settings"]["clients"][-1]["id"] = "00000000-0000-7000-8000-000000000003"
                cfg_rot["inbounds"][1]["settings"]["clients"][-1]["auth"] = "bbb333"
                changed, plans = sync.apply_sync(
                    cfg_rot, xray_bin=xray_bin, server=server, monitor_email="homelab-monitor", apply=True
                )
                self.assertTrue(changed)
                self.assertEqual(plans["client-in"]["rotate"], ["bob"])
                self.assertEqual(plans["hy2-in"]["rotate"], ["bob"])
                live_hy2 = sync.query_live_users(xray_bin, server, "hy2-in")
                self.assertEqual(live_hy2["bob"], ["bbb333"])

                # 4. Remove bob; homelab-monitor remains intact
                changed, plans = sync.apply_sync(
                    base_cfg, xray_bin=xray_bin, server=server, monitor_email="homelab-monitor", apply=True
                )
                self.assertTrue(changed)
                self.assertEqual(plans["client-in"]["remove"], ["bob"])
                self.assertEqual(plans["hy2-in"]["remove"], ["bob"])
                live_vless = sync.query_live_users(xray_bin, server, "client-in")
                self.assertIn("homelab-monitor", live_vless)
                self.assertNotIn("bob", live_vless)

                # Process never restarted
                self.assertEqual(proc.pid, pid_before)
                self.assertIsNone(proc.poll())
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
