#!/usr/bin/env bash
# Execute approval-gated exit rotation against staged vpn-infra-state.
set -euo pipefail

: "${ENVIRONMENT:?ENVIRONMENT must be set}"
: "${SLOT:?SLOT must be set}"
: "${VPN_INVENTORY_FILE:?VPN_INVENTORY_FILE must be set}"
: "${VPN_LOCAL_DIR:?VPN_LOCAL_DIR must be set}"
: "${VPN_STATE_DIR:?VPN_STATE_DIR must be set}"
: "${VPN_STATE_FILE:?VPN_STATE_FILE must be set}"
: "${VPN_NODES_FILE:?VPN_NODES_FILE must be set}"

FLAGS=()
if [ "${DRY_RUN:-true}" = "true" ]; then
  FLAGS+=(--dry-run)
fi
if [ "${FORCE_SKIP_PREFLIGHT:-false}" = "true" ]; then
  FLAGS+=(--force-skip-preflight)
fi
ATTEMPTS="${MAX_ATTEMPTS:-3}"
if ! printf '%s' "${ATTEMPTS}" | grep -Eq '^[1-8]$'; then
  echo "Invalid max_attempts '${ATTEMPTS}': must be an integer between 1 and 8." >&2
  exit 1
fi
FLAGS+=(--max-attempts "${ATTEMPTS}")

python3 scripts/rotation/rotate_exit.py \
  --slot "${SLOT}" \
  --inventory "ansible/${VPN_INVENTORY_FILE}" \
  --secrets "ansible/local/${VPN_LOCAL_DIR}/secrets.yml" \
  --state "${VPN_STATE_DIR}/${VPN_STATE_FILE}" \
  --known-hosts "${VPN_STATE_DIR}/known_hosts" \
  --nodes-json "${VPN_STATE_DIR}/${VPN_NODES_FILE}" \
  --ssh-key keys/vpn \
  --ssh-pubkey keys/vpn.pub \
  --ansible-dir ansible \
  "${FLAGS[@]}"

if [ "${DRY_RUN:-true}" != "true" ]; then
  cp "ansible/${VPN_INVENTORY_FILE}" "${VPN_STATE_DIR}/${VPN_INVENTORY_FILE}"
  if [ "${ENVIRONMENT}" = "test" ] && [ ! -f "${VPN_STATE_DIR}/inventory_pro.ini" ]; then
    cp "${VPN_STATE_DIR}/${VPN_NODES_FILE}" "${VPN_STATE_DIR}/nodes.json"
  fi
fi
