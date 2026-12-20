#!/usr/bin/env bash
# Remove staged secrets, SSH keys, inventories, rendered artifacts, and state dir.
set -euo pipefail

rm -rf keys ansible/inventory_test.ini ansible/inventory_pro.ini ansible/local ansible/rendered "${VPN_STATE_DIR:-}"
