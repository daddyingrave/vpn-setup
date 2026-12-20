# Upgrade Xray-core to `v26.11.9` and Migrate Relay-to-Exit Hop to `VLESS + XHTTP + REALITY`

## Goal

1. Upgrade `global.xray.version` from retracted `v26.10.17` to `v26.11.9`:
   - Incorporates `v26.10.21` (removes compromised RootCAs from retracted `v26.10.17`).
   - Incorporates `v26.10.31` (disables MPTCP by default for Linux kernel security fix `#7291`; adds `XHTTP` server `h2Params` / `OPTIONS` support).
   - Incorporates `v26.11.9` (upgrades `"fingerprint": "chrome"` from TSPU-targeted Chrome 133 to Chrome 155+ `hellochrome_155`).
2. Replace `VLESS + TCP + xtls-rprx-vision + REALITY` on the private `relay -> exit` hop with `VLESS + XHTTP + REALITY` (`mode: "stream-one"`) plus conservative `xmux` connection-pool limits (`maxConnections: 3` with periodic HTTP/2 rotation) to avoid raw Vision TCP concurrency patterns on the cross-border leg.
3. Remove the deprecated/unused `relay.xray.outbound.exit_link.fragment` configuration and template branch (`fragment` on `freedom` outbounds was ineffective against stateful TSPU reassembly and deprecated in `v26.10.31`).

## Non-Goals

- Do not add a second exit node or balancer/observatory configuration.
- Do not change client-facing relay ingress (`VLESS + XHTTP + REALITY` on `client-in`, `Hysteria2` on `hy2-in`), client share URIs, or Happ subscriptions.
- Do not rotate REALITY keys, ML-DSA-65 keys, client UUIDs, or `relay_to_exit_id`.
- Do not modify `exit.outbound.direct.settings` unless `v26.11.9` rejects legacy `noises` during matrix validation (keep compatible with `v26.3.27` / `v26.9.9` matrix rows).
- Do not touch `ansible/inventory_pro.ini` from automated tasks.

## Target Configuration Model

### `ansible/group_vars/all/00-global.yml`

```yaml
global:
  xray:
    version: "v26.11.9"
```

### `ansible/group_vars/exit/main.yml`

Keep `exit.xray.inbound.relay_link.xhttp.path` owned by the exit node (single source of truth projected into `xray_relay.exit_endpoint.inbound`, mirroring `port`, `reality`, and `mldsa65`):

```yaml
exit:
  xray:
    inbound:
      relay_link:
        port: 443
        flow: ""
        xhttp:
          path: "/api/v2/telemetry/sync"
          mode: "stream-one"
        reality:
          target: "www.schneider-electric.com:443"
          server_names:
            - "www.schneider-electric.com"
            - "schneider-electric.com"
          primary_server_name: "www.schneider-electric.com"
        mldsa65:
          enabled: true
```

*(Note: `mldsa65.enabled` stays `true` by default to keep the change scoped; it remains a single boolean toggle if you later want to test disabling it.)*

### `ansible/group_vars/relay/main.yml`

Replace `relay.xray.outbound.exit_link` with explicit XHTTP + `xmux` settings (and remove `fragment`):

```yaml
    outbound:
      exit_link:
        flow: ""
        xhttp:
          mode: "stream-one"
          xmux:
            max_connections: 3
            h_max_request_times: "600-900"
            h_max_reusable_secs: "1800-3000"
            h_keep_alive_period: 0
```

*Why these `xmux` defaults:*
- `maxConnections: 3` (with `maxConcurrency` omitted/`0`, since the two strategies are mutually exclusive in Xray) caps concurrent physical TCP connections from relay to exit at 3—below the ~4-connection TSPU threshold reported in `XTLS/Xray-core#7131`.
- `hMaxRequestTimes: "600-900"` and `hMaxReusableSecs: "1800-3000"` periodically recycle underlying HTTP/2 sessions instead of holding indefinite static streams.

---

## Implementation Steps

### Step 1: Upgrade Xray Core Version

- [x] Edit `ansible/group_vars/all/00-global.yml`: bump `global.xray.version` from `"v26.10.17"` to `"v26.11.9"`.

### Step 2: Update Public Exit & Relay Data Models

- [x] Edit `ansible/group_vars/exit/main.yml`:
  - Change `exit.xray.inbound.relay_link.flow` from `"xtls-rprx-vision"` to `""`.
  - Add `exit.xray.inbound.relay_link.xhttp` with `path: "/api/v2/telemetry/sync"` and `mode: "stream-one"`.
- [x] Edit `ansible/group_vars/relay/main.yml`:
  - Change `relay.xray.outbound.exit_link.flow` from `"xtls-rprx-vision"` to `""`.
  - Remove `relay.xray.outbound.exit_link.fragment`.
  - Add `relay.xray.outbound.exit_link.xhttp` with `mode: "stream-one"` and `xmux` (`max_connections: 3`, `h_max_request_times: "600-900"`, `h_max_reusable_secs: "1800-3000"`, `h_keep_alive_period: 0`).
  - Leave `relay.xray.inbound.vless` and `relay.hysteria` completely unchanged.

### Step 3: Update Exit and Relay Xray Config Templates

- [x] Edit `ansible/roles/xray_exit/templates/xray-exit.json.j2`:
  - Remove `"flow": "{{ inb.flow }}"` from `inbounds[0].settings.clients[0]` (`relay-in`).
  - Switch `inbounds[0].streamSettings.network` from `"tcp"` to `"xhttp"` and add:
    ```json
    "xhttpSettings": {
      "path": "{{ inb.xhttp.path }}",
      "mode": "{{ inb.xhttp.mode }}"
    },
    ```
  - Keep `realitySettings`, `sniffing`, `outbounds`, and `routing` unchanged.

- [x] Edit `ansible/roles/xray_relay/templates/xray-relay.json.j2`:
  - Remove the `{% if out.fragment.enabled %}` conditional and `fragment-out` outbound block.
  - In `foreign-out`:
    - Remove `"flow": "{{ out.flow }}"` from `settings.vnext[0].users[0]`.
    - Switch `streamSettings.network` from `"tcp"` to `"xhttp"` and add:
      ```json
      "xhttpSettings": {
        "path": "{{ ep.inbound.xhttp.path }}",
        "mode": "{{ out.xhttp.mode }}",
        "extra": {
          "xmux": {
            "maxConnections": {{ out.xhttp.xmux.max_connections | to_json }},
            "hMaxRequestTimes": {{ out.xhttp.xmux.h_max_request_times | to_json }},
            "hMaxReusableSecs": {{ out.xhttp.xmux.h_max_reusable_secs | to_json }},
            "hKeepAlivePeriod": {{ out.xhttp.xmux.h_keep_alive_period | to_json }}
          }
        }
      },
      ```
  - Keep `realitySettings` (`serverName`, `password`, `shortId`, `"fingerprint": "chrome"`, conditional `mldsa65Verify`), `client-in`, `hy2-in`, `block`, and `routing` unchanged.

### Step 4: Update Role Validations, Data Checks, and Contract Tests

- [x] Edit `ansible/roles/xray_exit/tasks/validate.yml`:
  - Assert `xray_exit.config.inbound.relay_link.flow is defined` and `| length == 0`.
  - Assert `xhttp.path | length > 1`, starts with `/`, and `xhttp.mode in ['packet-up', 'stream-up', 'stream-one', 'auto']`.
- [x] Edit `ansible/roles/xray_relay/tasks/validate.yml`:
  - Assert `exit_link.flow is defined` and `| length == 0`.
  - Assert `exit_link.fragment is not defined`.
  - Assert `exit_link.xhttp.mode in ['packet-up', 'stream-up', 'stream-one', 'auto']`.
  - Assert `exit_link.xhttp.xmux` fields (`max_connections`, `h_max_request_times`, `h_max_reusable_secs`, `h_keep_alive_period`) are defined and valid.
  - Assert `exit_endpoint.inbound.xhttp.path | length > 1`, starts with `/`, and `exit_endpoint.inbound.xhttp.mode in ['packet-up', 'stream-up', 'stream-one', 'auto']`.
- [x] Edit `ansible/playbooks/ops/check-data.yml`:
  - Mirror the updated `relay.xray.outbound.exit_link` and `exit.xray.inbound.relay_link` assertions.
- [x] Edit `ansible/playbooks/ops/test-contracts.yml`:
  - Update `Assert relay-to-exit link contract exists`:
    - Assert both `relay.xray.outbound.exit_link.flow == ''` and `exit.xray.inbound.relay_link.flow == ''`.
    - Assert `relay.xray.outbound.exit_link.xhttp.mode == exit.xray.inbound.relay_link.xhttp.mode`.
    - Assert `relay.xray.outbound.exit_link.fragment is not defined`.
    - Assert `exit.xray.inbound.relay_link.xhttp.path != relay.xray.inbound.vless.xhttp.path`.
  - Update template contract assertions to verify `xray-exit.json.j2` renders `xhttp`/`xhttpSettings` and neither template emits `fragment-out` or `xtls-rprx-vision`.
- [x] Edit `ansible/playbooks/ops/validate-render.yml`:
  - Parse `rendered_exit_config` in addition to `rendered_relay_config`.
  - Assert rendered `foreign-out` (relay) and `relay-in` (exit) both use `network: "xhttp"`, match on `xhttpSettings.path` and `mode`, omit `flow` on the relay-to-exit user, and include `xhttpSettings.extra.xmux.maxConnections` on the relay.

### Step 5: Local Validation & Loopback Matrix Verification

Run all non-production checks using `inventory_test.ini`:

```bash
cd ansible
ansible-playbook playbooks/ops/check-data.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-contracts.yml -i inventory_test.ini
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini
```

Verify specifically:
- `test-local-xray-matrix.yml` downloads `v26.11.9` into `ansible/.cache/xray-matrix/<platform>/v26.11.9/xray` and passes both VLESS (`client -> relay -> exit -> probe`) and Hysteria2 (`client -> relay -> exit -> probe`) probes across `v26.3.27`, `v26.9.9`, and `v26.11.9`.
- `v26.11.9` accepts `xray-exit.json` cleanly (check if `freedom.settings.noises` triggers any error or deprecation warning; if it causes a failure on `v26.11.9`, adjust `exit.yml` / `validate-render.yml` before rollout).
- Rendered client URIs and Happ subscriptions remain unchanged.

### Step 6: Operator Production Rollout (Manual — Uses `inventory_pro.ini`)

1. **Swap the blocked exit IP (`203.0.113.10`)** in Hetzner Cloud Console (power off exit $\rightarrow$ create & assign new Primary IPv4 $\rightarrow$ power on $\rightarrow$ delete old blocked IP).
2. **Update `ansible/inventory_pro.ini`** with the new `exit-node ansible_host=<NEW_IP>`.
3. **Deploy Xray upgrade + new XHTTP relay-to-exit config** (upgrading binaries first, then exit, then relay for minimal cutover blip):
   ```bash
   cd ansible
   ansible-playbook playbooks/deploy/infra.yml -i inventory_pro.ini
   ansible-playbook playbooks/deploy/exit.yml -i inventory_pro.ini
   ansible-playbook playbooks/deploy/relay.yml -i inventory_pro.ini
   ansible-playbook playbooks/deploy/verify.yml -i inventory_pro.ini
   ```
4. **Verify live chain**:
   - Confirm `/usr/local/bin/xray version` reports `26.11.9` on both relay and exit.
   - Confirm `systemctl is-active xray` is `active` on both nodes.
   - Confirm client VLESS and Hysteria2 connections pass web traffic cleanly (no client subscription re-import needed).
