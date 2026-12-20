#!/usr/bin/env bash
# Stage homelab/vpn-infra-state, SSH keypair, inventory, and decrypted local secrets.
set -euo pipefail

: "${ENVIRONMENT:?ENVIRONMENT must be set (test|production)}"
: "${STATE_BOT_TOKEN:?Missing VPN_STATE_BOT_TOKEN}"
: "${VAULT_PASSWORD:?Missing VPN_ANSIBLE_VAULT_PASSWORD}"
: "${SSH_PRIVATE_KEY:?Missing VPN_SSH_PRIVATE_KEY}"
: "${GITHUB_SERVER_URL:?GITHUB_SERVER_URL must be set}"
: "${GITHUB_ENV:?GITHUB_ENV must be set}"

REQUIRE_KNOWN_HOSTS="${REQUIRE_KNOWN_HOSTS:-true}"

case "${ENVIRONMENT}" in
  test)
    INVENTORY_FILE="inventory_test.ini"
    LOCAL_DIR="test"
    STATE_FILE="state/test.yml"
    NODES_FILE="nodes.test.json"
    ;;
  production)
    INVENTORY_FILE="inventory_pro.ini"
    LOCAL_DIR="production"
    STATE_FILE="state/production.yml"
    NODES_FILE="nodes.json"
    ;;
  *)
    echo "Unsupported environment: ${ENVIRONMENT}" >&2
    exit 1
    ;;
esac

STATE_DIR="$(mktemp -d /tmp/vpn-state.XXXXXX)"
{
  echo "VPN_STATE_DIR=${STATE_DIR}"
  echo "VPN_INVENTORY_FILE=${INVENTORY_FILE}"
  echo "VPN_LOCAL_DIR=${LOCAL_DIR}"
  echo "VPN_STATE_FILE=${STATE_FILE}"
  echo "VPN_NODES_FILE=${NODES_FILE}"
} >> "${GITHUB_ENV}"

AUTH_B64=$(printf 'x-access-token:%s' "${STATE_BOT_TOKEN}" | base64 | tr -d '\n')
git -c "http.${GITHUB_SERVER_URL}/.extraheader=AUTHORIZATION: basic ${AUTH_B64}" \
  clone --depth 1 "${GITHUB_SERVER_URL}/homelab/vpn-infra-state.git" "${STATE_DIR}"

if [ ! -s "${STATE_DIR}/${INVENTORY_FILE}" ]; then
  echo "homelab/vpn-infra-state must provide ${INVENTORY_FILE}." >&2
  exit 1
fi
if [ "${REQUIRE_KNOWN_HOSTS}" = "true" ] && [ ! -s "${STATE_DIR}/known_hosts" ]; then
  echo "homelab/vpn-infra-state must provide pinned known_hosts." >&2
  exit 1
fi

install -d -m 0700 keys "ansible/local/${LOCAL_DIR}" "${STATE_DIR}/state"
umask 077
printf '%s\n' "${VAULT_PASSWORD}" > "${STATE_DIR}/.vault-pass"
printf '%s\n' "${SSH_PRIVATE_KEY}" > keys/vpn
ssh-keygen -y -f keys/vpn > keys/vpn.pub
chmod 0644 keys/vpn.pub

cp "${STATE_DIR}/${INVENTORY_FILE}" "ansible/${INVENTORY_FILE}"
chmod 0600 "ansible/${INVENTORY_FILE}"
cp -R "${STATE_DIR}/local/${LOCAL_DIR}/." "ansible/local/${LOCAL_DIR}/"
chmod -R u=rwX,go= "ansible/local/${LOCAL_DIR}"

find "ansible/local/${LOCAL_DIR}" -type f | while IFS= read -r f; do
  if head -n 1 "$f" | grep -q '^\$ANSIBLE_VAULT;'; then
    ansible-vault decrypt --vault-password-file "${STATE_DIR}/.vault-pass" "$f"
  fi
done
