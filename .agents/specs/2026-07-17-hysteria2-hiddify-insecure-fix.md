# Hysteria2 Hiddify Compatibility Fix

## Problem

Hiddify (Android) clients failed to connect via Hysteria2 with:

```
CRYPTO_ERROR: tls: failed to verify certificate: x509: certificate signed by unknown authority
```

VLESS/REALITY connections worked fine. Only Hysteria2 was broken.

## Root Cause

The relay uses a self-signed TLS certificate for Hysteria2. The mitigation is
certificate pinning via the `pinSHA256` parameter in the `hysteria2://` URI,
which tells the client to verify the cert by its SHA-256 hash rather than by CA
chain.

Hiddify uses [ray2sing](https://github.com/hiddify/ray2sing) to convert
`hysteria2://` URIs into sing-box outbound config. The Hysteria2 URI parser in
ray2sing (`ray2sing/hysteria2.go`) only handles the following query parameters:

- `obfs`, `obfs-password`
- `ech`
- `sni`, `hostname`
- `insecure`

**`pinSHA256` is silently ignored.** The generated sing-box outbound gets
`insecure: false` (the default), so Hiddify attempts standard CA chain
verification, which always fails for a self-signed cert.

Additionally, sing-box's TLS certificate pinning field
(`certificate_public_key_sha256`) takes a **public key SHA-256** (SPKI hash) in
base64 format — a different value from the certificate SHA-256 used by
`pinSHA256` in the Hysteria2 URI spec and by Xray's `pinnedPeerCertSha256`.
There is no path from the `pinSHA256` URI parameter to a working sing-box TLS
pin for this cert type.

## Fix

Added `&insecure=1` to the generated `hysteria2://` URI in
`ansible/playbooks/common/build-client-uris.yml`.

The URI format is now:

```
hysteria2://<auth>@<relay>:443?pinSHA256=<hash>&sni=<sni>&insecure=1#Hysteria2
```

- **Xray-based clients (Happ iOS)**: `pinSHA256` is parsed and applied.
  `insecure` is not a recognized Xray TLS field in URI form and is ignored.
  Certificate pinning remains active.
- **Hiddify/sing-box clients**: `insecure=1` is recognised and applied.
  `pinSHA256` is still ignored by ray2sing, but `insecure=1` disables CA
  verification, which is the only viable path for a self-signed cert with these
  clients.

Also fixed a stale hardcoded `sni=www.apple.com` assertion in
`ansible/playbooks/ops/test-contracts.yml` (left over from a previous REALITY
target change to `www.samsung.com`). The check now uses
`relay.xray.inbound.vless.reality.primary_server_name` dynamically.

## Files Changed

- `ansible/playbooks/common/build-client-uris.yml` — added `&insecure=1` to
  the Hysteria2 URI template.
- `ansible/playbooks/ops/test-contracts.yml` — replaced hardcoded
  `www.apple.com` SNI assertion with a dynamic check against the configured
  relay primary server name.

## Verification

`ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini` passes
cleanly after these changes.
