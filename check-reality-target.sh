#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: ./check-reality-target.sh <domain> [port]

Validates a user-selected REALITY target domain:
  - DNS resolution through the local resolver
  - TLS 1.3 handshake with the provided SNI
  - Leaf certificate compatibility with the provided SNI
  - Certificate chain size
  - Copyable Ansible YAML

This script does not scan IP ranges and does not claim DPI bypass guarantees.
USAGE
}

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

domain="${1:-}"
port="${2:-443}"

if [[ -z "$domain" || "$domain" == "-h" || "$domain" == "--help" ]]; then
  usage
  exit 2
fi

if [[ ! "$domain" =~ ^[A-Za-z0-9.-]+$ ]]; then
  fail "domain contains unsupported characters: $domain"
fi

if [[ ! "$port" =~ ^[0-9]+$ ]]; then
  fail "port must be numeric: $port"
fi

command -v openssl >/dev/null 2>&1 || fail "openssl is required"

python_bin="${PYTHON:-}"
if [[ -z "$python_bin" ]]; then
  if command -v python3 >/dev/null 2>&1; then
    python_bin="python3"
  elif command -v python >/dev/null 2>&1; then
    python_bin="python"
  else
    fail "python3 or python is required for DNS and certificate name matching"
  fi
fi

addresses="$("$python_bin" - "$domain" <<'PY'
import socket
import sys

domain = sys.argv[1]
try:
    infos = socket.getaddrinfo(domain, None, type=socket.SOCK_STREAM)
except socket.gaierror as exc:
    raise SystemExit(f"DNS resolution failed: {exc}")

addresses = sorted({item[4][0] for item in infos})
if not addresses:
    raise SystemExit("DNS resolution returned no addresses")
for address in addresses:
    print(address)
PY
)" || fail "$addresses"

tls_status=0
tls_output="$(openssl s_client -connect "${domain}:${port}" -servername "$domain" -tls1_3 -showcerts </dev/null 2>&1)" || tls_status=$?

if [[ -z "$tls_output" ]]; then
  fail "TLS probe returned no output for ${domain}:${port}"
fi

if ! grep -Eq 'TLSv1\.3|Protocol *: TLSv1\.3|Protocol version: TLSv1\.3' <<<"$tls_output"; then
  printf '%s\n' "$tls_output" >&2
  if (( tls_status != 0 )); then
    fail "server did not show TLS 1.3 evidence with SNI $domain; openssl exited $tls_status"
  fi
  fail "server did not negotiate TLS 1.3 with SNI $domain"
fi

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

awk -v dir="$tmpdir" '
  /-----BEGIN CERTIFICATE-----/ { n++; file=sprintf("%s/cert-%02d.pem", dir, n); in_cert=1 }
  in_cert { print > file }
  /-----END CERTIFICATE-----/ { close(file); in_cert=0 }
' <<<"$tls_output"

leaf="$tmpdir/cert-01.pem"
[[ -s "$leaf" ]] || fail "TLS handshake did not return a certificate chain"

cert_names="$(
  (
    openssl x509 -in "$leaf" -noout -ext subjectAltName 2>/dev/null \
      || openssl x509 -in "$leaf" -noout -text 2>/dev/null \
      || true
  ) \
    | tr ',' '\n' \
    | sed -n 's/.*DNS://p' \
    | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' \
    | sort -u
)"

if [[ -z "$cert_names" ]]; then
  subject_output="$(openssl x509 -in "$leaf" -noout -subject 2>/dev/null || true)"
  cert_names="$(
    printf '%s\n' "$subject_output" \
      | sed -n 's/.*CN[[:space:]]*=[[:space:]]*\([^,/]*\).*/\1/p'
  )"
fi

[[ -n "$cert_names" ]] || fail "could not extract DNS names from the leaf certificate"

match="$("$python_bin" - "$domain" $cert_names <<'PY'
import sys

domain = sys.argv[1].lower().rstrip(".")
patterns = [item.lower().rstrip(".") for item in sys.argv[2:]]

def matches(pattern: str) -> bool:
    if pattern.startswith("*."):
        suffix = pattern[1:]
        return domain.endswith(suffix) and domain.count(".") == pattern.count(".")
    return domain == pattern

print("yes" if any(matches(pattern) for pattern in patterns) else "no")
PY
)"

if [[ "$match" != "yes" ]]; then
  printf 'Certificate DNS names:\n%s\n' "$cert_names" >&2
  fail "leaf certificate is not compatible with SNI $domain"
fi

chain_bytes=0
cert_count=0
for cert in "$tmpdir"/cert-*.pem; do
  [[ -e "$cert" ]] || continue
  cert_count=$((cert_count + 1))
  cert_bytes="$(openssl x509 -in "$cert" -outform DER | wc -c | tr -d '[:space:]')"
  chain_bytes=$((chain_bytes + cert_bytes))
done

if (( chain_bytes >= 3500 )); then
  profile="larger certificate chain; usually a better fit for relay-to-exit REALITY when ML-DSA is enabled, but still test from your target networks"
else
  profile="smaller certificate chain; usually a better fit for client-facing relay ingress, but still test from your target networks"
fi

printf 'Domain: %s\n' "$domain"
printf 'Port: %s\n' "$port"
printf 'Resolved addresses:\n%s\n' "$addresses"
printf 'Certificate DNS names:\n%s\n' "$cert_names"
printf 'Certificate count: %s\n' "$cert_count"
printf 'Certificate chain DER size: %s bytes\n' "$chain_bytes"
printf 'Assessment: %s\n\n' "$profile"

cat <<YAML
Ansible YAML:
reality:
  target: "${domain}:${port}"
  server_names:
    - "${domain}"
  primary_server_name: "${domain}"
YAML
