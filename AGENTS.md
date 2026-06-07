# AGENTS.md — Current Architecture

> **Source of truth:** Ansible configuration in `ansible/`

## Overview

This repository manages a censorship-resistant Xray deployment with three server roles:

- `relay`: public entry point for clients
- `exit`: foreign egress node for routed traffic
- `subscriptions`: HTTPS endpoint that serves per-client subscription data

Traffic has two explicit hops:

- client ingress: client to relay
- private egress hop: relay to exit

The relay exposes two always-on client-facing transports:

- VLESS over REALITY
- Hysteria as a UDP-based path

The exit accepts only relay traffic and forwards it to the public internet.

## High-Level Flow

```text
client
  -> relay (VLESS/REALITY or Hysteria)
  -> exit (VLESS/REALITY)
  -> internet
```

Separately:

```text
client
  -> subscriptions server (HTTPS)
  -> per-client subscription payload
```

## Node Responsibilities

### Relay

The relay is the client ingress node.

It is responsible for:

- authenticating end clients
- terminating the client-facing transport
- exposing both the standard and fallback client entry paths
- forwarding all proxied traffic to the exit node
- applying any relay-side transport shaping used for the relay-to-exit leg

### Exit

The exit is the egress node.

It is responsible for:

- accepting only the relay-to-exit connection
- terminating the second proxy leg
- forwarding traffic to the destination internet hosts
- keeping the relay-to-exit security boundary isolated from end-client identities

### Subscriptions

The subscriptions node is a separate delivery component.

It is responsible for:

- serving subscription content over HTTPS through Cloudflare
- rendering one subscription payload per client
- distributing plain client connection data and routing payloads
- rejecting direct origin access from non-Cloudflare sources
- keeping subscription delivery separate from the proxy data path

## Deployment Shape

The Ansible lifecycle is split into prepare, deploy, and ops phases.

Prepare:

- create local private artifacts per environment
- keep subscription salt stable across runs
- choose public targets outside deployment and commit only the selected values

Deploy:

- infrastructure setup and Xray installation
- relay configuration
- exit configuration
- subscription server deployment
- service verification

Ops:

- local render validation
- contract checks between relay, exit, and subscriptions
- URI generation and optional live connection testing

The full deployment entry point is `ansible/site.yml`, which imports the deploy playbooks.

## Repository Structure

The important parts of the repository are:

- `ansible/inventory*.ini`: environment selection and private local file paths
- `ansible/group_vars/`: committed shared public configuration
- `ansible/local/<environment>/`: private local artifacts selected by inventory
- `ansible/roles/xray_relay/`: relay Xray config and host-side tasks
- `ansible/roles/xray_exit/`: exit Xray config and host-side tasks
- `ansible/roles/happ_subscriptions/`: subscription server deployment and rendered subscription content
- `ansible/roles/xray_install/`: Xray installation and service setup
- `ansible/roles/xray_verify/`: service health checks
- `ansible/playbooks/prepare/`: local create-if-missing private artifact helpers
- `ansible/playbooks/deploy/`: deployment entry points
- `ansible/playbooks/ops/`: rendering, validation, and operator utilities
- `white-probe/`: optional provider-specific helper for finding or allocating a relay VM whose IP is present in whitelist data
- `check-reality-target.sh`: deterministic validator for user-selected REALITY target domains

## Setup Helpers

The repository includes helper tooling for setup, not for runtime proxy traffic:

- `white-probe/`: optional provider-specific helper for finding or allocating a relay VM whose IP is present in whitelist data.
- `russia-mobile-internet-whitelist`: external whitelist data expected as a Git submodule in the public repository.
- `check-reality-target.sh`: deterministic validator for user-selected REALITY target domains.

Helper output must be copied into inventory or group variables by the operator. Runtime configuration remains owned by Ansible.

## Client Delivery Model

The current client delivery model is subscription-driven.

The repository generates:

- client share URIs for direct import workflows
- per-client subscription payloads served by the subscriptions server

The subscription server is part of the deployed architecture, not an external convenience tool.

## Operational Notes

- This document is intentionally architecture-level only.
- Do not treat it as the source of exact runtime values.
- For any live detail, inspect the Ansible vars, templates, and inventory currently in the repo.

## Engineering Rules

- Treat `ansible/` as the source of truth for runtime configuration.
- Prefer inventory, `hostvars`, role inputs, and projected variables over hardcoded `group_vars` file loads.
- Never edit, rewrite, rename, read for values, stage, commit, or otherwise touch `ansible/inventory_pro.ini`; it is private operator state.
- Never run Ansible or any other command with `ansible/inventory_pro.ini` or `-i inventory_pro.ini`. Use a non-production inventory such as `inventory_test.ini` for validation.
- VLESS and Hysteria are mandatory relay client transports; do not add enable/disable flags or conditional deployment paths for either transport.
- Keep prepare, deploy, and ops responsibilities separate.
- Do not redeploy from diagnostic or validation playbooks.
- For behavior changes, add or update focused tests or validation checks.
- Before reporting a change complete, run the narrow relevant checks plus `ansible-playbook playbooks/ops/validate.yml` when the change affects rendered config, contracts, subscriptions, or deployment behavior.

## Working with specs and plans

Specs must be saved under `.agents/specs`
Plans must be saved under `.agents/plans`

Plan/spec file name should start from the date in format 2026-12-24 followed by a short hyphen-delimited brief
description.
