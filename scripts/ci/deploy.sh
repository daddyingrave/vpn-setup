#!/usr/bin/env bash
# Execute an Ansible deployment playbook against staged vpn-infra-state.
set -euo pipefail

: "${TARGET:?TARGET must be set}"
: "${VPN_INVENTORY_FILE:?VPN_INVENTORY_FILE must be set}"
: "${VPN_STATE_DIR:?VPN_STATE_DIR must be set}"

cd ansible
export ANSIBLE_HOST_KEY_CHECKING=True
export ANSIBLE_SSH_ARGS="-o ControlMaster=auto -o ControlPersist=60s -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${VPN_STATE_DIR}/known_hosts"

case "${TARGET}" in
  all)
    PLAYBOOK="site.yml"
    ;;
  infra|relay|exit|monitoring|subscriptions|sync-clients|sync-subscriptions|verify)
    PLAYBOOK="playbooks/deploy/${TARGET}.yml"
    ;;
  *)
    echo "Unsupported target: ${TARGET}" >&2
    exit 1
    ;;
esac

EXTRA_ARGS=()
if [ -n "${LIMIT_PATTERN:-}" ]; then
  EXTRA_ARGS+=(--limit "${LIMIT_PATTERN}")
fi
if [ "${CHECK_MODE:-false}" = "true" ]; then
  EXTRA_ARGS+=(--check --diff)
fi

ansible-playbook "${PLAYBOOK}" -i "${VPN_INVENTORY_FILE}" "${EXTRA_ARGS[@]}"
