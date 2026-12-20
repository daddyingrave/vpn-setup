#!/usr/bin/env bash
# Update clients.yml, sync live relay without restart, and publish Happ files.
set -euo pipefail

: "${ACTION:?ACTION must be set (add|remove|rotate)}"
: "${CLIENT_NAME:?CLIENT_NAME must be set}"
: "${VPN_INVENTORY_FILE:?VPN_INVENTORY_FILE must be set}"
: "${VPN_LOCAL_DIR:?VPN_LOCAL_DIR must be set}"
: "${VPN_STATE_DIR:?VPN_STATE_DIR must be set}"

cd ansible
export ANSIBLE_HOST_KEY_CHECKING=True
export ANSIBLE_SSH_ARGS="-o ControlMaster=auto -o ControlPersist=60s -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${VPN_STATE_DIR}/known_hosts"

if ! printf '%s' "${CLIENT_NAME}" | grep -Eq '^[A-Za-z0-9_.-]+$'; then
  echo "Invalid client_name '${CLIENT_NAME}'." >&2
  exit 1
fi

ansible-playbook playbooks/prepare/manage-client.yml \
  -i "${VPN_INVENTORY_FILE}" \
  -e "client_action=${ACTION}" \
  -e "client_name=${CLIENT_NAME}"

if [ "${DRY_RUN:-true}" = "true" ]; then
  ansible-playbook playbooks/deploy/sync-clients.yml \
    -i "${VPN_INVENTORY_FILE}" \
    --check
  echo "DRY RUN complete: no live changes made and vpn-infra-state not modified."
  exit 0
fi

ansible-playbook playbooks/deploy/sync-clients.yml \
  -i "${VPN_INVENTORY_FILE}"

SUB_EXTRA_ARGS=()
if [ "${SHOW_URL:-true}" = "true" ] && { [ "${ACTION}" = "add" ] || [ "${ACTION}" = "rotate" ]; }; then
  SUB_EXTRA_ARGS+=(-e "print_subscription_for=${CLIENT_NAME}")
fi

ansible-playbook playbooks/deploy/sync-subscriptions.yml \
  -i "${VPN_INVENTORY_FILE}" \
  "${SUB_EXTRA_ARGS[@]}"

ansible-vault encrypt \
  --vault-password-file "${VPN_STATE_DIR}/.vault-pass" \
  --output "${VPN_STATE_DIR}/local/${VPN_LOCAL_DIR}/clients.yml" \
  "local/${VPN_LOCAL_DIR}/clients.yml"
chmod 0600 "${VPN_STATE_DIR}/local/${VPN_LOCAL_DIR}/clients.yml"
