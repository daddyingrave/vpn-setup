# Xray-Core `allowInsecure` Migration Design

## Problem Context
As of version v26.1.18, XTLS/Xray-core strictly rejects the `allowInsecure: true` TLS flag, and this removal was hard-triggered on June 1, 2026. This breaks clients using Hysteria through the relay since the relay uses a self-signed certificate, which clients previously verified by bypassing security checks with `allowInsecure`. 

To fix this, clients must use `pinnedPeerCertSha256` (or `pinSHA256` in URIs). This requires hashing the relay's self-signed certificate and distributing the hash in client subscriptions.

## Design Goals
1. Provide a deterministic, stable certificate hash to clients so subscriptions don't break if a relay is rebuilt.
2. Remove all usage of `allowInsecure` / `insecure=1` across the repository.
3. Automatically update `xray-test-client.json.j2` and generated client subscription URIs to use certificate pinning.

## Architecture & Components

### 1. Local Preparation (`ansible/playbooks/prepare/generate-secrets.yml`)
The Ansible local preparation phase will be responsible for the deterministic generation of the Hysteria certificate.
- **Certificate Generation:** Add `openssl` tasks to generate an ECDSA private key and a self-signed certificate. These will be saved directly to the local environment folder (`ansible/local/{{ env }}/hysteria_cert.pem` and `hysteria_key.pem`).
- **Hash Computation:** Add a task to calculate the SHA-256 hash of the DER-encoded certificate.
- **State Storage:** Persist the generated hash into `ansible/local/{{ env }}/secrets.yml` under `secrets.relay.hysteria.cert_hash`. This ensures the hash is available locally for the subscriptions server without needing to query the relay.

### 2. Relay Node Deployment (`ansible/roles/xray_relay/tasks/main.yml`)
The relay server will no longer manage its own certificate lifecycle.
- **Artifact Transfer:** Replace the dynamic `openssl` certificate generation tasks with a simple Ansible `copy` task to push the locally generated `hysteria_cert.pem` and `hysteria_key.pem` to the relay.
- **Cleanup:** Remove tasks checking for certificate Identity/SNI mismatches.

### 3. Client & Subscription Updates
With the deterministic hash available globally via the secrets dictionary:
- **`ansible/playbooks/common/build-client-uris.yml`**: Modify the Hysteria URI generation. Replace `?insecure=1` with `?pinSHA256={{ secrets.relay.hysteria.cert_hash }}`.
- **`ansible/templates/xray-test-client.json.j2`**: In the Hysteria outbound `tlsSettings`, remove `"allowInsecure": true` and replace it with `"pinnedPeerCertSha256": "{{ xray_test_client.secrets.relay.hysteria.cert_hash }}"` (must be a string, NOT an array).

## SNI Validation Requirement
Xray's QUIC implementation (via quic-go) strictly validates the SNI against the server certificate. Therefore:
1. The certificate generated during the `prepare` phase **must** be created for the exact domain specified in `relay.hysteria.sni` (e.g. `vk.com`), rather than a generic name like `hysteria.local`. This requires loading the relay's variables into the `prepare` playbook.
2. The relay's Hysteria inbound `tlsSettings` **must** include a `serverName` field matching the certificate's CN/SAN. Without it, quic-go's TLS stack rejects the client SNI with `tls: unrecognized name`.

### Relay Inbound Template Change
```json
"tlsSettings": {
  "serverName": "{{ hy.sni }}",
  "alpn": ["h3"],
  "certificates": [...]
}
```

## Data Flow
1. Operator runs `prepare` playbooks locally.
2. Cert, key, and SHA256 hash are created and stored in local state.
3. Operator runs `deploy` playbooks.
4. Relay receives the cert and key.
5. Subscription server renders payloads containing `pinSHA256=[hash]`.
6. End-clients fetch subscriptions and connect to the relay securely using certificate pinning.

## Error Handling & Edge Cases
- If the local certificate files exist but the hash is missing in `secrets.yml`, the prepare playbook should regenerate the hash.
- The CN/SNI of the certificate must match the `xray_relay.hysteria.sni` variable, meaning we need this variable accessible during the `prepare` phase.

## Scope & Testing
- Deploying the `prepare` playbook to verify deterministic generation.
- Inspecting rendered subscription URIs and `xray-test-client.json.j2` to confirm `allowInsecure` is gone and `pinSHA256` is populated.
- (Manual) Validating connection using an Xray-core v26.1.18+ client.
