#!/usr/bin/env bash
# Generate ephemeral CI test inventory and synthetic secrets (no real credentials).
set -euo pipefail

cp ansible/inventory_test.example.ini ansible/inventory_test.ini
sed -i \
  -e 's/REPLACE_WITH_TEST_RELAY_IP/192.0.2.10/g' \
  -e 's/REPLACE_WITH_TEST_EXIT_IP/192.0.2.20/g' \
  -e 's/^# exit-secondary ansible_host=REPLACE_WITH_TEST_SECONDARY_EXIT_IP$/exit-secondary ansible_host=192.0.2.30/' \
  ansible/inventory_test.ini

cd ansible
ansible-playbook playbooks/prepare/init-environment.yml -i inventory_test.ini
ansible-playbook playbooks/prepare/generate-subscription-secret.yml -i inventory_test.ini
ansible-playbook playbooks/prepare/generate-clients.yml -i inventory_test.ini
ansible-playbook playbooks/prepare/add-client.yml -i inventory_test.ini -e client_name=test
ansible-playbook playbooks/prepare/generate-secrets.yml -i inventory_test.ini
