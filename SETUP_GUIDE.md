# Setup Guide

## TLDR: Clean Server Setup

```bash
git clone --recurse-submodules <repo-url>
cd <repo>

ansible --version
openssl version
xray version
uuid7_python=
for py in python3 python3.14; do
  if command -v "$py" >/dev/null 2>&1 && "$py" - <<'PY'
import uuid
raise SystemExit(0 if hasattr(uuid, "uuid7") else 1)
PY
  then
    uuid7_python="$py"
    break
  fi
done
test -n "$uuid7_python"
echo "uuid7 ok: $uuid7_python"

mkdir -p keys
ssh-keygen -t ed25519 -f keys/vpn -N ''

cp ansible/inventory_test.example.ini ansible/inventory_test.ini
# Edit ansible/inventory_test.ini:
# - relay-node ansible_host
# - exit-node ansible_host
# - subscriptions-node ansible_host and subscription_domain
# - subscription_tier, usually "test" for test and "pro" for production
# - ansible_user
# - SSH key paths if not using keys/vpn

./check-reality-target.sh max.ru
./check-reality-target.sh www.schneider-electric.com
# Review and edit ansible/group_vars/relay/main.yml
# Review and edit ansible/group_vars/exit/main.yml
# Review and edit ansible/group_vars/subscriptions/main.yml

cd ansible
ansible-playbook playbooks/prepare/init-environment.yml -i inventory_test.ini
ansible-playbook playbooks/prepare/add-client.yml -i inventory_test.ini -e client_name=alice
ansible-playbook playbooks/bootstrap.yml -i inventory_test.ini
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini
ansible-playbook site.yml -i inventory_test.ini
ansible-playbook playbooks/ops/generate-client-uri.yml -i inventory_test.ini
ansible-playbook playbooks/ops/test-connection.yml -i inventory_test.ini -e test_client_name=alice
```

By default, `bootstrap.yml` connects as `root` using the
`ansible_ssh_private_key_file` from inventory, then creates the inventory
`ansible_user`. Use `--ask-pass` if root SSH requires a password, or pass
`-e bootstrap_root_private_key_file=/absolute/path/to/provider/root/key` if root
SSH uses a different key than the one in inventory.

If the provider disables root SSH and gives you a sudo-capable login user, pass
that initial login user instead:

```bash
cd ansible
ansible-playbook playbooks/bootstrap.yml -i inventory_test.ini \
  -e bootstrap_login_user=ubuntu \
  -e bootstrap_login_private_key_file=/absolute/path/to/provider/key
```

Replace `ubuntu` with the provider account, for example `debian`, `admin`, or
the account shown in the provider console. Add `--ask-become-pass` if that user
requires a sudo password.

## Initialize Dependencies

Clone with submodules:

```bash
git clone --recurse-submodules <repo-url>
cd <repo>
```

If the repository was cloned without submodules:

```bash
git submodule update --init --recursive
```

Install or verify local operator dependencies before running Ansible:

```bash
ansible --version
openssl version
xray version
uuid7_python=
for py in python3 python3.14; do
  if command -v "$py" >/dev/null 2>&1 && "$py" - <<'PY'
import uuid
raise SystemExit(0 if hasattr(uuid, "uuid7") else 1)
PY
  then
    uuid7_python="$py"
    break
  fi
done
test -n "$uuid7_python"
echo "uuid7 ok: $uuid7_python"
```

The prepare and standard validation playbooks use the local `xray` binary to
generate Reality and ML-DSA key material and to validate rendered Xray configs.
The local Xray matrix playbook does not use the system `xray`; it detects the
operator host OS and architecture, downloads the requested Xray release archives
into `ansible/.cache/xray-matrix`, and runs those project-local binaries. The
prepare playbooks use `openssl` for salts, short IDs, Hysteria auth values, and
local TLS certificates. The UUID generator needs Python with `uuid.uuid7`
available as either `python3` or `python3.14`.

Create or choose the SSH key Ansible will install for the operator user. The
example inventories and `ansible/ansible.cfg` default to `../keys/vpn`:

```bash
mkdir -p keys
ssh-keygen -t ed25519 -f keys/vpn -N ''
```

If you use a different key path, set `ansible_ssh_private_key_file` and
`bootstrap_public_key_file` in the inventory, or pass
`-e bootstrap_public_key_file=/absolute/path/to/key.pub` during bootstrap.

## Optional: Probe For A Whitelisted Relay IP

`white-probe` can allocate and discard VMs in https://vds.selectel.ru/ until it finds an address contained
in the `russia-mobile-internet-whitelist` submodule data.

```bash
cd white-probe
cp .env.example .env
# Fill VSCALE_TOKEN and VSCALE_SSH_KEY_NAME.
# Add manually rejected whitelisted IPs to false-positive.txt if needed.
go run . -max-attempts 20
```

`white-probe` reads `.env` automatically when run from the `white-probe/`
directory. Exported shell variables still take precedence over `.env` values.
The local `false-positive.txt` file is intentionally ignored by Git; use it for
IP addresses that appear in the whitelist but fail manual testing.

The helper is provider-specific. If you do not use that provider, allocate VMs
manually and use the whitelist data only as reference material.

## Choose REALITY Targets

Choose domains manually. Good candidates should support TLS 1.3 on port 443,
present a certificate compatible with the exact SNI, and be plausible for the
network path where the node is deployed.

Validate each selected domain:

```bash
./check-reality-target.sh www.example.com
```

Copy the generated YAML into the relevant public configuration:

- `ansible/group_vars/relay/main.yml` for the client-facing relay target.
- `ansible/group_vars/exit/main.yml` for the relay-to-exit target.

The validator measures certificate chain size and gives a practical hint for
client-facing versus relay-to-exit use. It does not guarantee DPI bypass.

Subscription origins can run in two HTTPS-only modes:

- Cloudflare-protected mode: keep
  `ansible/group_vars/subscriptions/main.yml` value
  `subscriptions.cloudflare.origin_only: true`. Ansible restricts origin HTTPS
  traffic to Cloudflare source ranges; update those ranges from Cloudflare's
  official list when Cloudflare changes them.
- Direct-origin mode: set `subscriptions.cloudflare.origin_only: false`.
  Ansible exposes subscription HTTPS directly on the configured port and uses
  the role-managed self-signed certificate. Clients must accept that
  certificate model.

## Standard Workflow

```bash
cd ansible
cp inventory_test.example.ini inventory_test.ini
# Edit inventory_test.ini for relay, exit, subscriptions, operator user,
# SSH key paths, private local file paths, subscription domain, and
# subscription_tier.

# Create local private artifacts selected by inventory_test.ini:
# - local/test/clients.yml
# - local/test/secrets.yml
# - local/test/subscription_secret.yml
# - local/test/hysteria_cert.pem
# - local/test/hysteria_key.pem
ansible-playbook playbooks/prepare/init-environment.yml -i inventory_test.ini

# Add at least one client; validation fails when clients.yml is empty.
ansible-playbook playbooks/prepare/add-client.yml -i inventory_test.ini -e client_name=alice

# Bootstrap fresh servers and create the inventory ansible_user.
ansible-playbook playbooks/bootstrap.yml -i inventory_test.ini

# Validate private data, rendered configs, and cross-node contracts locally.
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini

# Test local Xray client, relay, and exit handshakes before deployment.
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini

# Deploy infrastructure, relay, exit, subscriptions, and service verification.
ansible-playbook site.yml -i inventory_test.ini
```

`playbooks/prepare/init-environment.yml` imports:

- `playbooks/prepare/generate-clients.yml`
- `playbooks/prepare/generate-secrets.yml`
- `playbooks/prepare/generate-subscription-secret.yml`

So secrets creation is covered by the standard workflow. These prepare playbooks
create missing local artifacts and preserve existing operator data.

Use `inventory.example.ini` as the production template and keep the edited copy
in `inventory_pro.ini`. The test inventory should keep `subscription_tier=test`;
the production inventory should set `subscription_tier=pro`. The rendered Happ
profile title is `subscriptions.app.profile_title` plus the inventory tier, for
example `Profile (test)` or `Profile (pro)`.

This repository intentionally does not configure a default Ansible inventory.
Always pass `-i inventory_pro.ini` for production or `-i inventory_test.ini` for
test; playbook runs without an explicit inventory fail early.

Run `bootstrap.yml` once for fresh hosts. Bootstrap connects as the initial
provider login user and creates the non-root user from inventory `ansible_user`.
By default the initial login user is `root`.

## Important Files

- `ansible/site.yml` deploys the full setup.
- `ansible/playbooks/bootstrap.yml` bootstraps a new host as `root`.
- `ansible/playbooks/prepare/init-environment.yml` creates missing local private files for an environment.
- `ansible/playbooks/prepare/add-client.yml` adds a client to the inventory-selected clients file.
- `ansible/playbooks/ops/validate.yml` renders and validates local configs.
- `ansible/playbooks/ops/generate-client-uri.yml` renders subscription and direct-import client URIs.
- `ansible/playbooks/ops/test-connection.yml` optionally runs live local connection tests.
- `ansible/inventory*.example.ini` contains safe placeholder inventory templates.
- `ansible/inventory*.ini` contains ignored local inventories for real environments.
- `ansible/group_vars/` contains committed shared public configuration.
- `ansible/local/<environment>/` contains private local operator data selected by inventory.
- `white-probe/` contains an optional provider-specific relay IP helper.
- `check-reality-target.sh` validates manually selected REALITY target domains.

## Private Local Files

Private local files are selected by inventory. For production, the example
inventory points at:

- `ansible/local/production/secrets.yml`
- `ansible/local/production/clients.yml`
- `ansible/local/production/subscription_secret.yml`
- `ansible/local/production/hysteria_cert.pem`
- `ansible/local/production/hysteria_key.pem`

For test, the example inventory points at:

- `ansible/local/test/secrets.yml`
- `ansible/local/test/clients.yml`
- `ansible/local/test/subscription_secret.yml`
- `ansible/local/test/hysteria_cert.pem`
- `ansible/local/test/hysteria_key.pem`

These files are local operator data. They are intentionally ignored by Git.
Do not delete or regenerate them unless you intend to rotate client material,
subscription URLs, or the pinned Hysteria certificate hash distributed to
clients.

## Bootstrap

The example inventories use `ansible_user=operator` as an example operator user.
You can change that value in inventory; bootstrap will create the same user.

Bootstrap connects to each host as the initial provider login user, creates the
inventory `ansible_user`, installs the SSH public key, and disables password SSH
login. Run it before `site.yml` on fresh hosts:

```bash
cd ansible
ansible-playbook playbooks/bootstrap.yml -i inventory_pro.ini
```

The default public key installed by bootstrap is `keys/vpn.pub` from the
repository root. Override it with `bootstrap_public_key_file` if your inventory
uses another deployment key. The default private key used for the initial root
login is `ansible_ssh_private_key_file` from inventory.

If root SSH requires a password, add `--ask-pass`. If root SSH requires a
provider key different from the deployment key, pass it as:

```bash
ansible-playbook playbooks/bootstrap.yml -i inventory_pro.ini \
  -e bootstrap_root_private_key_file=/absolute/path/to/provider/root/key
```

If root SSH is disabled, use the provider's sudo-capable login account:

```bash
ansible-playbook playbooks/bootstrap.yml -i inventory_pro.ini \
  -e bootstrap_login_user=ubuntu \
  -e bootstrap_login_private_key_file=/absolute/path/to/provider/key
```

Add `--ask-become-pass` if that provider account can sudo only with a password.
If the provider does not allow root SSH and does not provide any sudo-capable
login user, create the operator user through cloud-init, the provider console,
or rescue access before running Ansible.

To choose a different public key to install for the inventory user:

```bash
cd ansible
ansible-playbook playbooks/bootstrap.yml \
  -i inventory_pro.ini \
  -e bootstrap_public_key_file=/absolute/path/to/id_ed25519.pub
```

After bootstrap, `site.yml` connects as the same `ansible_user` already defined
in inventory.

## Client Management

Add clients through the prepare playbook so the inventory-selected local clients
file is updated:

```bash
cd ansible
ansible-playbook playbooks/prepare/add-client.yml -i inventory_test.ini -e client_name=alice
```

Generate client URI output with:

```bash
cd ansible
ansible-playbook playbooks/ops/generate-client-uri.yml -i inventory_test.ini
```

## Validation And Deployment

Run local validation before deployment:

```bash
cd ansible
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini
```

Run the deterministic local Xray matrix before deployment when changing Xray
versions, relay/exit templates, client URI behavior, Reality settings, or
Hysteria settings:

```bash
cd ansible
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini
```

The first run downloads the Happ compatibility anchor version `v26.3.27` and
the configured `global.xray.version` into `ansible/.cache/xray-matrix` for the
detected local platform. Later runs reuse verified cached binaries. The playbook
renders the main relay, exit, and shared test-client templates with local
loopback values. It does not SSH to inventory hosts, does not restart services,
and does not deploy anything.

To select a specific client:

```bash
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini \
  -e xray_matrix_client_name=alice
```

To keep rendered configs and logs for inspection:

```bash
ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini \
  -e xray_matrix_keep_work_dir=true
```

If you intentionally maintain a local rendered golden baseline, enable the
optional exact-diff check with:

```bash
ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini \
  -e validate_render_compare_baseline=true
```

Deploy all roles:

```bash
cd ansible
ansible-playbook site.yml -i inventory_test.ini
```

Run optional live connection tests after deployment:

```bash
cd ansible
ansible-playbook playbooks/ops/test-connection.yml -i inventory_test.ini \
  -e test_client_name=alice
```

## Publication Guard

Before publishing or preparing a fresh public commit, run:

```bash
./scripts/check-publication-ready.sh
```

The guard fails if tracked files include real inventories, local Ansible
artifacts, generated configs, private key material, local environment files,
internal planning docs, or removed helper scripts.

## Maintainer Publication Flow

Do not publish old Git history from a private working copy. After review and a
passing publication guard, initialize fresh history in a sanitized tree or in a
new sibling directory.

After fresh `git init`, add the whitelist data as a public HTTPS submodule:

```bash
git submodule add https://github.com/hxehex/russia-mobile-internet-whitelist.git russia-mobile-internet-whitelist
git submodule update --init --recursive
./scripts/check-publication-ready.sh
```

## Checklist

- Dependencies and submodules are initialized.
- Local `ansible`, `openssl`, `xray`, and Python with `uuid.uuid7` are available.
- SSH key exists and matches inventory.
- Inventory defines relay, exit, and subscriptions hosts, plus subscription domain.
- New hosts were bootstrapped with the intended operator user.
- Inventory points at the intended local private files.
- Prepare created local secrets, clients, subscription salt, and Hysteria TLS artifacts.
- At least one client was added.
- Relay and exit public target settings are reviewed.
- `ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini` succeeds for test.
- `ansible-playbook playbooks/ops/test-local-xray-matrix.yml -i inventory_test.ini` succeeds before deployment-sensitive Xray changes.
- `./scripts/check-publication-ready.sh` passes before publication.
