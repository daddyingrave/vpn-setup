# Upgrade Xray-core from `v26.5.3` to `v26.10.17`

## Goal

Upgrade `global.xray.version` from `v26.5.3` to `v26.10.17` (latest upstream release), verify compatibility with legacy Happ clients (`v26.3.27`) and current Happ clients (`v26.9.9`), and validate local rendering, contracts, and local loopback matrix handshakes.

## Steps

1. Update `global.xray.version` in `ansible/group_vars/all/00-global.yml` from `v26.5.3` to `v26.10.17`.
2. Verify baseline contracts and local matrix (`v26.3.27` and `v26.10.17`):
   - `ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini`
   - `ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini`
3. After baseline verification passes, add `v26.9.9` (current Happ client core) and cross-version client-to-server verification (`client v26.3.27 -> relay/exit {{ global.xray.version }}`) to the local matrix and re-run validation and matrix checks.
