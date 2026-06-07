# XHTTP Reality Ingress Design

## Problem Context

The current client-facing VLESS ingress is `VLESS + REALITY + TCP/raw + xtls-rprx-vision`. Recent field reports from Russia suggest this profile is a poor fit for the current censorship environment. In this repository, Hysteria2 still works as a separate UDP ingress, and both client ingress paths share the same private relay-to-exit VLESS/REALITY hop. That points the VLESS failure at the exposed client-to-relay ingress profile, not at the relay-to-exit architecture.

This change should rebuild the client-facing VLESS profile around `VLESS + XHTTP + REALITY`. It should not preserve the old TCP/Vision profile because it has no current operational value. Hysteria2 must remain unchanged.

## Goals

1. Replace the client-facing VLESS/REALITY TCP ingress with an XHTTP/REALITY ingress.
2. Make the relay client-facing VLESS configuration explicitly XHTTP-only.
3. Keep the existing Hysteria2 configuration, cert generation, subscription URI, and firewall behavior unchanged.
4. Keep the relay-to-exit private VLESS/REALITY/Vision hop unchanged.
5. Use `www.apple.com` as the client-facing REALITY target/SNI for the Russia-path test rollout.
6. Update subscription output so clients receive XHTTP VLESS links without any Vision flow parameter.
7. Update validation and contracts so the old TCP/Vision client-ingress shape cannot silently survive.

## Non-Goals

- Do not add a second backward-compatible VLESS profile.
- Do not preserve `transport.network: tcp` for the client-facing VLESS ingress.
- Do not change Hysteria2 settings, Hysteria2 cert generation, Hysteria2 secrets, or Hysteria2 subscription links.
- Do not change relay-to-exit VLESS/REALITY settings.
- Do not rotate REALITY keys or client UUIDs.
- Do not change the subscription delivery architecture.
- Do not introduce Cloudflare proxying for the proxy data path.

## Configuration Model

The client-facing VLESS config should become explicitly XHTTP-only:

```yaml
relay:
  xray:
    inbound:
      vless:
        port: 443
        flow: ""
        xhttp:
          path: "/api/v1/push/events"
          mode: "stream-one"
        reality:
          target: "www.apple.com:443"
          server_names:
            - "www.apple.com"
          primary_server_name: "www.apple.com"
        mldsa65:
          enabled: false
```

The old `relay.xray.inbound.vless.transport` block should be removed. Client-facing `flow` should stay present as an explicit empty string so the absence of Vision flow is visible in committed vars and easy to validate.

The path `/api/v1/push/events` is intentionally boring application-shaped traffic. It avoids proxy-shaped names such as `/xhttp`, `/vless`, `/proxy`, `/vpn`, and `/ray`. It also avoids Cloudflare-specific paths such as `/cdn-cgi/trace` because the proxy ingress is not behind Cloudflare.

## Rendered Relay Behavior

The relay client-facing VLESS inbound should render:

```json
{
  "tag": "client-in",
  "protocol": "vless",
  "settings": {
    "clients": [
      {
        "id": "<client UUID>",
        "email": "<client name when present>"
      }
    ],
    "decryption": "none"
  },
  "streamSettings": {
    "network": "xhttp",
    "xhttpSettings": {
      "path": "/api/v1/push/events",
      "mode": "stream-one"
    },
    "security": "reality",
    "realitySettings": {
      "target": "www.apple.com:443",
      "serverNames": ["www.apple.com"],
      "privateKey": "<relay REALITY private key>",
      "shortIds": ["<short ids>"]
    }
  }
}
```

No client object in this inbound should contain `flow`.

The relay Hysteria2 inbound should remain behaviorally unchanged. The relay `foreign-out` outbound to the exit should remain TCP/REALITY/Vision and continue to use the existing relay-to-exit identity and exit REALITY material.

## Client Config And Subscription URI

Generated test-client config should use the same XHTTP settings as the relay:

```json
{
  "protocol": "vless",
  "settings": {
    "vnext": [
      {
        "address": "<relay address>",
        "port": 443,
        "users": [
          {
            "id": "<client UUID>",
            "encryption": "none"
          }
        ]
      }
    ]
  },
  "streamSettings": {
    "network": "xhttp",
    "xhttpSettings": {
      "path": "/api/v1/push/events",
      "mode": "stream-one"
    },
    "security": "reality",
    "realitySettings": {
      "serverName": "www.apple.com",
      "fingerprint": "chrome",
      "password": "<relay REALITY public key>",
      "shortId": "<relay short id>"
    }
  }
}
```

Generated VLESS share URIs should have this shape:

```text
vless://<uuid>@<relay-ip>:443?encryption=none&security=reality&sni=www.apple.com&fp=chrome&pbk=<public-key>&sid=<short-id>&type=xhttp&path=%2Fapi%2Fv1%2Fpush%2Fevents&mode=stream-one#www.apple.com
```

The `path` query value should be URL-encoded. The URI must not include `flow=`.

Hysteria2 URI generation must remain unchanged:

```text
hysteria2://<auth>@<relay-ip>:443?pinSHA256=<hash>&sni=<hysteria-sni>#hysteria2
```

## Validation Rules

Update source-data and role validation so the new model is enforced:

- `relay.xray.inbound.vless.port` must be a number.
- `relay.xray.inbound.vless.flow` must be defined and empty.
- `relay.xray.inbound.vless.xhttp.path` must be defined, non-empty, and start with `/`.
- `relay.xray.inbound.vless.xhttp.mode` must be one of `packet-up`, `stream-up`, `stream-one`, or `auto`.
- `relay.xray.inbound.vless.transport` must be absent.
- `relay.xray.inbound.vless.reality.target` must be non-empty.
- `relay.xray.inbound.vless.reality.server_names` must be non-empty.
- `relay.xray.inbound.vless.reality.primary_server_name` must be present in `server_names`.
- `relay.xray.inbound.vless.mldsa65.enabled` must remain boolean.

The default and intended mode is `stream-one` for the current Russia-path performance test. Other modes are allowed by validation because they are real Xray XHTTP modes, but committed vars should use `stream-one` unless a target-network test proves it is blocked.

Existing Hysteria validation should stay unchanged.

## Contract Checks

Update ops contract checks so rendered subscription content proves the new behavior:

- Every VLESS URI contains `type=xhttp`.
- Every VLESS URI contains `sni=www.apple.com`.
- Every VLESS URI contains `path=%2Fapi%2Fv1%2Fpush%2Fevents`.
- Every VLESS URI contains `mode=stream-one`.
- No VLESS URI contains `flow=`.
- Hysteria URI checks remain unchanged.
- Relay and exit still agree on the relay-to-exit identity and flow.
- REALITY primary names still belong to their allowlists.

## Render Validation

The normal ops validation should continue to be the required local validation command:

```bash
cd ansible
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
```

Expected rendered properties:

- `xray-relay.json` client inbound has `streamSettings.network == "xhttp"`.
- `xray-relay.json` client inbound has `xhttpSettings.path == "/api/v1/push/events"`.
- `xray-relay.json` client inbound has `xhttpSettings.mode == "stream-one"`.
- `xray-relay.json` client VLESS users do not contain `flow`.
- `xray-test-client.json` VLESS outbound has `network == "xhttp"`.
- `xray-test-client.json` VLESS outbound does not contain user `flow`.
- `client-uris.txt` and Happ subscription payloads contain XHTTP VLESS URIs without `flow=`.
- Hysteria rendered config and Hysteria share URI remain unchanged except for incidental file generation timestamps outside semantic content.

The rendered relay, exit, and test-client configs should pass `xray run -test` with the local Xray binary. When possible, the same rendered configs should also be tested with Xray `v26.3.27`, because that is the Happ iOS compatibility anchor observed in current logs.

## Implementation Boundaries

Expected touched areas:

- `ansible/group_vars/relay/main.yml`
- `ansible/roles/xray_relay/templates/xray-relay.json.j2`
- `ansible/templates/xray-test-client.json.j2`
- `ansible/playbooks/common/build-client-uris.yml`
- `ansible/roles/xray_relay/tasks/validate.yml`
- `ansible/playbooks/ops/check-data.yml`
- `ansible/playbooks/ops/test-contracts.yml`
- Focused render/contract validation expectations if any existing assertions encode the old TCP/Vision assumptions.

Files related only to Hysteria2 should not be modified unless a test expectation needs to assert that Hysteria output is preserved.

## Rollout

This will be tested against the test environment first. Real users are not protected by backward compatibility in this change because the current VLESS profile is considered non-functional. Hysteria remains the preserved operational fallback.

After implementation, the expected operator flow is:

```bash
cd ansible
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
```

The implementation closeout must provide the exact test-environment deployment command using the operator's selected inventory file. The committed repository currently contains only example inventory filenames, so the design must not invent a private inventory name.
