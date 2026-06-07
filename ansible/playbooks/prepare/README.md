# Prepare Lifecycle

This directory contains local-only preparation steps that create private
artifacts before deployment.

## Private artifacts

Inventories choose the private file paths for each environment:

- `subscription_tier`
- `private_secrets_file`
- `private_clients_file`
- `private_subscription_file`

These files live under `ansible/local/<environment>/` and are ignored by Git.
Use `inventory*.example.ini` as templates and keep edited real inventories in
ignored `inventory*.ini` files.

Use `subscription_tier=test` for the test inventory and `subscription_tier=pro`
for the production inventory. Happ subscription names append this tier to the
base profile title.

Common inventory-selected paths are:

- `ansible/local/production/secrets.yml`
- `ansible/local/production/clients.yml`
- `ansible/local/production/subscription_secret.yml`
- `ansible/local/test/secrets.yml`
- `ansible/local/test/clients.yml`
- `ansible/local/test/subscription_secret.yml`

## Stability rules

- `subscription.salt` is stable state. Do not overwrite it unless you intend to rotate every subscription URL.
- Secrets and clients are also local operator data and must not be committed.
- The prepare playbooks only create files when they are missing.

## Local prerequisites

- `xray` must be available on `PATH` to generate Reality and ML-DSA material.
- `openssl` must be available on `PATH` to generate salts, short IDs, and Hysteria auth values.
- Python with `uuid.uuid7` support must be available as either `python3` or `python3.14`.

## Target selection

- SNI and REALITY target selection stays outside deployment.
- Use the scanner workflow to choose candidate targets, then record only the selected values in committed `group_vars/`.
- After changing targets, run `ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini`.

## Typical flow

1. Copy `inventory_test.example.ini` to `inventory_test.ini` and edit it.
2. Run `ansible-playbook playbooks/prepare/init-environment.yml -i inventory_test.ini`.
3. Add clients with `ansible-playbook playbooks/prepare/add-client.yml -i inventory_test.ini -e client_name=alice`.
4. Bootstrap fresh hosts with `ansible-playbook playbooks/bootstrap.yml -i inventory_test.ini`.
5. Review selected public SNI/Reality targets in tracked `group_vars/`.
6. Validate with `ansible-playbook playbooks/ops/validate.yml -i inventory_test.ini`.
7. Deploy with `ansible-playbook site.yml -i inventory_test.ini`.
