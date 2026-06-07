# XHTTP Reality Ingress Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Rebuild the client-facing VLESS/REALITY ingress as XHTTP/REALITY while preserving Hysteria2 and the relay-to-exit hop.

**Architecture:** Keep the current three-node relay/exit/subscriptions architecture. Replace only the relay client-facing VLESS transport and its generated client artifacts. Hysteria2 remains the UDP fallback on the relay, and relay-to-exit remains TCP VLESS/REALITY/Vision.

**Tech Stack:** Ansible, Jinja2, Xray JSON config, Happ share URIs, local Xray semantic validation.

---

### Step 1: Add Red Contract Coverage

- [x] Update `ansible/playbooks/ops/test-contracts.yml` so the generated VLESS share URI must use XHTTP.

Add assertions to the existing "Assert generated client URI entries are complete" loop:

```yaml
- item.vless_uri is search('([?&])type=xhttp([&#]|$)')
- item.vless_uri is search('([?&])path=%2Fapi%2Fv1%2Fpush%2Fevents([&#]|$)')
- item.vless_uri is search('([?&])mode=stream-one([&#]|$)')
- item.vless_uri is not search('([?&])flow=')
```

Run the focused contract test and confirm it fails against the current TCP/Vision implementation:

```bash
cd ansible
ansible-playbook playbooks/ops/test-contracts.yml -i inventory_test.ini
```

Expected failure before implementation: at least one generated VLESS URI does not contain `type=xhttp`, does not contain the encoded XHTTP path, or still contains `flow=`.

### Step 2: Change Public Relay Data Model

- [x] Update `ansible/group_vars/relay/main.yml` for the new explicit XHTTP model.

Replace the current client-facing VLESS `flow` and `transport` settings with:

```yaml
flow: ""
xhttp:
  path: "/api/v1/push/events"
  mode: "stream-one"
```

Keep these fields unchanged:

```yaml
port: 443
reality:
  target: "max.ru:443"
  primary_server_name: "max.ru"
mldsa65:
  enabled: false
```

Set the client-facing REALITY allowlist to only the primary SNI for the first implementation:

```yaml
server_names:
  - "max.ru"
```

Do not modify `relay.hysteria` or `relay.xray.outbound.exit_link`.

### Step 3: Render XHTTP in Relay and Local Client Configs

- [x] Update `ansible/roles/xray_relay/templates/xray-relay.json.j2`.

For the `client-in` VLESS inbound:

```json
"network": "xhttp",
"xhttpSettings": {
  "path": "{{ vx.xhttp.path }}",
  "mode": "{{ vx.xhttp.mode }}"
},
```

Remove the client `flow` emission from the client-facing `settings.clients` objects. Leave relay-to-exit outbound user `flow` untouched.

- [x] Update `ansible/templates/xray-test-client.json.j2`.

For the VLESS outbound used by local validation:

```json
"network": "xhttp",
"xhttpSettings": {
  "path": "{{ xray_test_client.relay.xray.inbound.vless.xhttp.path }}",
  "mode": "{{ xray_test_client.relay.xray.inbound.vless.xhttp.mode }}"
},
```

Remove the VLESS client `flow` field from the local test client. Leave the Hysteria2 outbound untouched.

### Step 4: Generate XHTTP Client URIs

- [x] Update `ansible/playbooks/common/build-client-uris.yml`.

Generate VLESS URIs without `flow=` and with explicit XHTTP query parameters:

```jinja
~ '&type=xhttp'
~ '&path=' ~ (relay.xray.inbound.vless.xhttp.path | replace('/', '%2F'))
~ '&mode=' ~ relay.xray.inbound.vless.xhttp.mode
```

Keep the existing Hysteria2 URI generation unchanged.

- [x] Update `ansible/templates/client-uris.txt.j2`.

Replace the old transport header with an XHTTP-specific header:

```jinja
# Relay: {{ relay_address }}:{{ relay.xray.inbound.vless.port }} | Transport: xhttp | Path: {{ relay.xray.inbound.vless.xhttp.path }} | Mode: {{ relay.xray.inbound.vless.xhttp.mode }}
```

### Step 5: Update Validation Guards

- [x] Update `ansible/roles/xray_relay/tasks/validate.yml`.

The relay role must assert:

```yaml
- xray_relay.config.inbound.vless.flow is defined
- xray_relay.config.inbound.vless.flow | length == 0
- xray_relay.config.inbound.vless.transport is not defined
- xray_relay.config.inbound.vless.xhttp.path | length > 1
- xray_relay.config.inbound.vless.xhttp.path is search('^/')
- xray_relay.config.inbound.vless.xhttp.mode in ['packet-up', 'stream-up', 'stream-one', 'auto']
```

Keep existing REALITY, ML-DSA, Hysteria2, and relay-to-exit assertions.

- [x] Update `ansible/playbooks/ops/check-data.yml`.

Mirror the same source-data assertions for `relay.xray.inbound.vless`.

### Step 6: Validate

- [x] Run the focused data and contract checks:

```bash
cd ansible
ansible-playbook playbooks/ops/check-data.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-contracts.yml -i inventory_test.ini
```

- [x] Run the full local validation entrypoint:

```bash
cd ansible
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
```

Expected result: all Ansible checks pass, rendered JSON is valid, local Xray semantic validation passes, and Nginx validation is either passed or explicitly skipped if `nginx` is unavailable.

- [x] Verify rendered artifacts directly:

```bash
rg -n '"network": "xhttp"|"xhttpSettings"|flow|type=xhttp|path=%2Fapi%2Fv1%2Fpush%2Fevents|protocol": "hysteria"' ansible/rendered/current
```

Expected result:

- `xray-relay.json` client inbound has `network: "xhttp"` and `xhttpSettings`.
- `xray-test-client.json` VLESS outbound has `network: "xhttp"` and `xhttpSettings`.
- Client-facing VLESS artifacts do not contain `flow=`.
- Relay-to-exit Xray config still contains `xtls-rprx-vision`.
- Hysteria2 artifacts still render.

- [x] Validate rendered configs with the Happ compatibility anchor Xray `26.3.27` and configured managed-host Xray `v26.5.3`.

If local `xray version` is already `26.3.27`, use it for the first matrix entry:

```bash
xray version
xray run -test -c ansible/rendered/current/validation/xray-relay.json
xray run -test -c ansible/rendered/current/xray-exit.json
xray run -test -c ansible/rendered/current/xray-test-client.json
```

Download and test the configured managed-host version:

```bash
tmpdir="$(mktemp -d /tmp/xray-v26.5.3.XXXXXX)"
curl -fsSL -o "$tmpdir/xray.zip" https://github.com/XTLS/Xray-core/releases/download/v26.5.3/Xray-macos-arm64-v8a.zip
unzip -q "$tmpdir/xray.zip" -d "$tmpdir"
"$tmpdir/xray" version
"$tmpdir/xray" run -test -c ansible/rendered/current/validation/xray-relay.json
"$tmpdir/xray" run -test -c ansible/rendered/current/xray-exit.json
"$tmpdir/xray" run -test -c ansible/rendered/current/xray-test-client.json
```

### Step 7: Commit

- [x] Review the final diff:

```bash
git diff --check
git diff --stat
git diff -- ansible/group_vars/relay/main.yml ansible/roles/xray_relay/templates/xray-relay.json.j2 ansible/templates/xray-test-client.json.j2 ansible/playbooks/common/build-client-uris.yml ansible/roles/xray_relay/tasks/validate.yml ansible/playbooks/ops/check-data.yml ansible/playbooks/ops/test-contracts.yml ansible/templates/client-uris.txt.j2
```

- [x] Commit the plan and implementation:

```bash
git add .agents/plans/2026-06-06-xhttp-reality-ingress-implementation.md ansible/group_vars/relay/main.yml ansible/roles/xray_relay/templates/xray-relay.json.j2 ansible/templates/xray-test-client.json.j2 ansible/playbooks/common/build-client-uris.yml ansible/roles/xray_relay/tasks/validate.yml ansible/playbooks/ops/check-data.yml ansible/playbooks/ops/test-contracts.yml ansible/templates/client-uris.txt.j2
git add ansible/rendered/current
git commit -m "Implement XHTTP Reality ingress"
```
