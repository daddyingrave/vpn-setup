#!/usr/bin/env bash
# Commit and push explicit file paths back to homelab/vpn-infra-state.
set -euo pipefail

: "${STATE_BOT_TOKEN:?Missing VPN_STATE_BOT_TOKEN}"
: "${GITHUB_SERVER_URL:?GITHUB_SERVER_URL must be set}"
: "${VPN_STATE_DIR:?VPN_STATE_DIR must be set}"
: "${COMMIT_MSG:?COMMIT_MSG must be set}"

if [ "$#" -eq 0 ]; then
  echo "Usage: $0 <path> [<path>...]" >&2
  exit 1
fi

cd "${VPN_STATE_DIR}"
if [ -z "$(git status --porcelain)" ]; then
  echo "No vpn-infra-state changes to push."
  exit 0
fi

git config user.name "${VPN_STATE_BOT_NAME:-vpn-state-bot}"
git config user.email "${VPN_STATE_BOT_EMAIL:-vpn-state-bot@git.example.com}"
git add "$@"
git commit -m "${COMMIT_MSG}"

AUTH_B64=$(printf 'x-access-token:%s' "${STATE_BOT_TOKEN}" | base64 | tr -d '\n')
git -c "http.${GITHUB_SERVER_URL}/.extraheader=AUTHORIZATION: basic ${AUTH_B64}" push origin HEAD:main
