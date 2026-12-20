#!/usr/bin/env python3
"""Render non-secret nodes.json from inventory, decrypted secrets.yml, and state YAML."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.rotation.common import build_nodes_json, load_exit_relay_link_port, load_state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate nodes.json for home-lab monitoring")
    parser.add_argument("--inventory", required=True, type=Path, help="Path to Ansible inventory INI")
    parser.add_argument("--secrets", required=True, type=Path, help="Path to decrypted secrets.yml")
    parser.add_argument("--state", type=Path, default=None, help="Optional path to state YAML")
    parser.add_argument(
        "--ansible-dir",
        type=Path,
        default=REPO_ROOT / "ansible",
        help="Path to Ansible directory containing group_vars/exit/main.yml",
    )
    parser.add_argument("--output", required=True, type=Path, help="Destination nodes.json path")
    args = parser.parse_args(argv)

    inv_text = args.inventory.read_text(encoding="utf-8")
    secrets_doc = yaml.safe_load(args.secrets.read_text(encoding="utf-8")) or {}
    state_doc = load_state(args.state) if args.state else {}
    exit_port = load_exit_relay_link_port(args.ansible_dir)

    nodes = build_nodes_json(inv_text, secrets_doc, state_doc, exit_port=exit_port)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(nodes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
