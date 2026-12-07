#!/usr/bin/env bash
# Smoke test of the built server image (CI): it starts, listens on all interfaces inside the
# container (SMEARGLE_HOST), answers /health, refuses requests without a key and serves the
# eight tools with a key. Usage: scripts/smoke_image.sh IMAGE
set -euo pipefail

img=${1:?usage: smoke_image.sh IMAGE}
suffix=$$
vol="smeargle-smoke-$suffix"
name="smeargle-smoke-$suffix"
base="http://127.0.0.1:18000"
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm "$vol" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() { echo "smoke test failed: $*" >&2; docker logs "$name" >&2 2>&1 || true; exit 1; }

docker volume create "$vol" >/dev/null
run() { docker run --rm -v "$vol:/data" "$img" "$@"; }

# The crawler normally creates the index; an empty one is enough here. The key goes to a shell
# variable only (never echoed).
run python -c "from smeargle.store import Store; Store('/data/smeargle.db').close()"
key=$(run python scripts/keys.py create smoke 2>/dev/null | tail -n 1)
[ -n "$key" ] || fail "no key created"

docker run -d --name "$name" -v "$vol:/data" -p 127.0.0.1:18000:8000 \
  -e ALLOWED_HOSTS="127.0.0.1:18000" "$img" >/dev/null

up=0
for _ in $(seq 1 30); do
  if curl -fsS "$base/health" >/dev/null 2>&1; then up=1; break; fi
  sleep 1
done
[ "$up" = 1 ] || fail "/health did not answer within 30 s"

code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$base/mcp" \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
[ "$code" = 401 ] || fail "/mcp without key answered $code, expected 401"

rpc() {
  curl -fsS -X POST "$base/mcp" -H 'content-type: application/json' \
    -H 'accept: application/json, text/event-stream' -H "x-api-key: $key" -d "$1"
}
tools=$(rpc '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | jq '.result.tools | length')
[ "$tools" = 8 ] || fail "tools/list returned $tools tools, expected 8"
version=$(rpc '{"jsonrpc":"2.0","id":3,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' \
  | jq -r '.result.serverInfo.version')
case "$version" in ""|null) fail "serverInfo.version is empty" ;; esac
echo "smoke test ok: image $img, version $version"
