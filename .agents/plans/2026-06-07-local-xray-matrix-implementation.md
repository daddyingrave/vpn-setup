# Local Xray Matrix Implementation Plan

> Updated after implementation feedback on 2026-06-07: tests for this feature must be Ansible-native. Do not add a shell test harness.

**Goal:** Build a deterministic local Xray integration matrix that downloads project-local Xray binaries, renders loopback client/relay/exit configs, starts the full chain, and probes both VLESS/REALITY/XHTTP and Hysteria2 paths before deployment.

**Architecture:** Add a new local-only ops playbook guarded by the existing explicit-inventory check. The playbook loads inventory-selected clients/secrets, detects the operator host OS and architecture, resolves each matrix Xray binary into an ignored project cache, projects loopback values into the main relay, exit, and shared test-client templates, starts local Xray processes in dependency order, probes a local HTTP endpoint through both client SOCKS listeners, then stops processes and cleans temporary files in an `always` block.

**Test Strategy:** All structural and contract tests live in Ansible, primarily `ansible/playbooks/ops/test-contracts.yml`. The contract playbook must assert that `tests/local-xray-matrix.test.sh` does not exist, so shell-based test harnesses cannot return unnoticed.

## Current Implementation Tasks

- [x] Add `ansible/.cache/` to `.gitignore` for project-local Xray binary downloads.
- [x] Add `ansible/playbooks/ops/test-local-xray-matrix.yml` as the local-only matrix entry point.
- [x] Add `ansible/playbooks/ops/local-xray-matrix-row.yml` for per-version binary resolution, render, process supervision, probing, diagnostics, and cleanup.
- [x] Render main config templates from the local matrix and remove dedicated `ansible/templates/local-xray-matrix/` config templates.
- [x] Add Ansible-native structural coverage to `ansible/playbooks/ops/test-contracts.yml`.
- [x] Remove `tests/local-xray-matrix.test.sh`.
- [x] Update documentation and agent plan/spec references so validation uses Ansible commands only.

## Required Verification

Run from `ansible/` with an explicit non-production inventory:

```bash
ansible-playbook playbooks/ops/test-contracts.yml -i inventory_test.ini
ansible-playbook --syntax-check playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini
```

The final local matrix run may download Xray binaries the first time. Subsequent runs should reuse `ansible/.cache/xray-matrix`.

## Constraints

- Never use `inventory_pro.ini` for this work.
- Never rely on a default inventory.
- Never use `which xray` or any system-installed Xray binary for matrix execution.
- Keep the matrix playbook localhost-only and non-deploying.
- Keep cleanup in an `always` block and include role/version/log context in diagnostics.
