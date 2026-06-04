# Xray-Core `allowInsecure` Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate Xray Hysteria outbound connections from the deprecated `allowInsecure: true` to `pinnedPeerCertSha256` by deterministically generating a certificate locally and distributing its hash to clients.

**Architecture:** We will generate the Hysteria certificate and private key in the local `prepare` phase, compute its DER SHA-256 hash, and store it in `secrets.yml`. The relay deployment will copy these pre-generated files, and the subscription generation will inject the hash into client URIs and test configs.

**Tech Stack:** Ansible, OpenSSL, Xray-core

---

### Task 1: Generate Certificate Locally (`generate-secrets.yml`)

**Files:**
- Modify: `ansible/playbooks/prepare/generate-secrets.yml`

- [ ] **Step 1: Add OpenSSL key and certificate generation tasks**

In `ansible/playbooks/prepare/generate-secrets.yml`, add the following tasks before or after the reality keys generation block. Make sure to use the `command` module similar to existing tasks.

```yaml
- name: Load relay variables for certificate generation
  ansible.builtin.include_vars:
    file: "{{ ansible_root }}/group_vars/relay/main.yml"
    name: relay_vars
  when: not private_secrets_stat.stat.exists

- name: Generate self-signed TLS certificate for Hysteria2
  command: >
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1
    -keyout {{ secrets_dir }}/hysteria_key.pem
    -out {{ secrets_dir }}/hysteria_cert.pem
    -days 3650 -nodes
    -subj "/CN={{ relay_vars.relay.hysteria.sni }}"
    -addext "subjectAltName=DNS:{{ relay_vars.relay.hysteria.sni }}"
    -addext "basicConstraints=critical,CA:FALSE"
    -addext "keyUsage=critical,digitalSignature,keyEncipherment"
    -addext "extendedKeyUsage=serverAuth"
  args:
    creates: "{{ secrets_dir }}/hysteria_cert.pem"
```

- [ ] **Step 2: Add task to extract DER SHA-256 hash**

Add a shell command to compute the SHA-256 of the DER format:

```yaml
- name: Extract SHA-256 hash of Hysteria2 certificate
  shell: >
    openssl x509 -in {{ secrets_dir }}/hysteria_cert.pem -outform DER | openssl dgst -sha256 | awk '{print $2}'
  register: hysteria_cert_hash
  changed_when: false
```

- [ ] **Step 3: Update `secrets.yml` structure**

Modify the `Update local secrets dict` and `Write secrets back to file` logic in `generate-secrets.yml` so that `secrets.relay.hysteria.cert_hash` is populated with `hysteria_cert_hash.stdout`. (Ensure the dictionary structure creates `hysteria` under `relay` if it doesn't exist).

- [ ] **Step 4: Commit**

```bash
git add ansible/playbooks/prepare/generate-secrets.yml
git commit -m "feat: generate deterministic hysteria certificate"
```

### Task 2: Update Xray Relay Deployment

**Files:**
- Modify: `ansible/roles/xray_relay/tasks/main.yml`

- [ ] **Step 1: Remove dynamic generation tasks**

Remove the following tasks from `ansible/roles/xray_relay/tasks/main.yml`:
- `Check existing Hysteria2 TLS cert CN`
- `Check existing Hysteria2 TLS cert SANs`
- `Remove stale Hysteria2 TLS cert (identity mismatch)`
- `Generate self-signed TLS certificate for Hysteria2`

- [ ] **Step 2: Add copy tasks for local certificates**

Replace them with an Ansible copy task to move the locally generated certs to the relay:

```yaml
- name: Copy Hysteria2 TLS certificate and key from local
  copy:
    src: "{{ inventory_dir }}/local/{{ env }}/hysteria_cert.pem"
    dest: "{{ xray_relay.hysteria.tls.cert }}"
    owner: nobody
    group: nogroup
    mode: "0600"
  when: xray_relay.hysteria.enabled

- name: Copy Hysteria2 TLS key from local
  copy:
    src: "{{ inventory_dir }}/local/{{ env }}/hysteria_key.pem"
    dest: "{{ xray_relay.hysteria.tls.key }}"
    owner: nobody
    group: nogroup
    mode: "0600"
  when: xray_relay.hysteria.enabled
```

- [ ] **Step 3: Commit**

```bash
git add ansible/roles/xray_relay/tasks/main.yml
git commit -m "refactor: copy deterministic hysteria cert to relay"
```

### Task 3: Update Client Subscriptions and Test Config

**Files:**
- Modify: `ansible/playbooks/common/build-client-uris.yml`
- Modify: `ansible/templates/xray-test-client.json.j2`

- [ ] **Step 1: Modify `hysteria_uri` generation**

In `ansible/playbooks/common/build-client-uris.yml`, locate the `hysteria_uri` template section and replace `?insecure=1` with `?pinSHA256={{ secrets.relay.hysteria.cert_hash }}`.

```diff
-          ~ '?insecure=1&sni=' ~ relay.hysteria.sni
+          ~ '?pinSHA256=' ~ secrets.relay.hysteria.cert_hash ~ '&sni=' ~ relay.hysteria.sni
```

- [ ] **Step 2: Modify `xray-test-client.json.j2`**

In `ansible/templates/xray-test-client.json.j2`, under `outbounds` tag `hy2-chain`, inside `tlsSettings`, change `allowInsecure` to `pinnedPeerCertSha256`.

```diff
         "tlsSettings": {
-          "allowInsecure": true,
+          "pinnedPeerCertSha256": ["{{ xray_test_client.secrets.relay.hysteria.cert_hash }}"],
           "serverName": "{{ xray_test_client.relay.hysteria.sni }}",
```

- [ ] **Step 3: Commit**

```bash
git add ansible/playbooks/common/build-client-uris.yml ansible/templates/xray-test-client.json.j2
git commit -m "fix: migrate from allowInsecure to pinnedPeerCertSha256"
```
