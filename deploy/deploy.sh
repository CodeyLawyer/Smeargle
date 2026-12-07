#!/usr/bin/env bash
#
# Deploy Smeargle on the shared edge host (run ON THE SERVER from the checkout, e.g. /opt/smeargle).
# Follows the deploy contract of the edge host:
#   1. preflight, nothing changed yet
#   2. remember the RUNNING images (by image id) as rollback targets
#   3. git pull --ff-only (SKIP_PULL=1 skips)
#   4. get the images (IMAGE_SOURCE=load|pull|build), tag with the Git revision
#   5. (no migration step: the crawler migrates the SQLite schema, the server only reads)
#   6. up -d --no-build, so exactly the prepared images run
#   7. wait for the server healthcheck; on failure (or any error after start) tag the old
#      images back, start them, exit 1
#
# Images are built in CI (spec section 6), not on the host:
#   IMAGE_SOURCE=load    (default) docker load -i "$IMAGE_FILE": the CI artifact
#                        `smeargle-images` (smeargle-images.tar.gz), copied to the host
#   IMAGE_SOURCE=pull    docker compose pull (needs registry `image:` names in compose.yaml)
#   IMAGE_SOURCE=build   explicit fallback: build on the host (uses the host's build cache)
# Other options (environment):
#   SKIP_PULL=1          do not run git pull
#   HEALTH_TIMEOUT=90    seconds to wait for "healthy" (healthcheck interval is 15 s)
#   KEEP_REVISIONS=2     old revision tags kept besides current and rollback
set -euo pipefail

cd "$(dirname "$0")/.."

IMAGE_SOURCE="${IMAGE_SOURCE:-load}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-90}"
KEEP_REVISIONS="${KEEP_REVISIONS:-2}"
SERVER_IMAGE="smeargle:latest"
CRAWLER_IMAGE="smeargle-crawler:latest"
ROLLBACK_SERVER="smeargle:rollback"
ROLLBACK_CRAWLER="smeargle-crawler:rollback"

say() { printf '\n######## %s\n' "$*"; }
die() { printf 'FAIL  %s\n' "$*" >&2; exit 1; }

case "$HEALTH_TIMEOUT" in ''|*[!0-9]*) die "HEALTH_TIMEOUT must be a positive integer (seconds)" ;; esac
[ "$HEALTH_TIMEOUT" -gt 0 ] || die "HEALTH_TIMEOUT must be a positive integer (seconds)"
case "$KEEP_REVISIONS" in ''|*[!0-9]*) die "KEEP_REVISIONS must be a non-negative integer" ;; esac

# 1. Preflight ------------------------------------------------------------------------------
say "preflight"
command -v docker >/dev/null 2>&1 || die "docker not found"
for f in .env.server .env.crawler; do
  [ -f "$f" ] || die "$f is missing (copy ${f}.example and fill it in; chmod 600)"
done
if [ ! -r keys/keys.json ]; then
  die "keys/keys.json is missing or not readable by $(id -un) (the keys directory is owned by uid 10001, mode 700: run as root, or create keys first, see deploy/DEPLOY.md)"
fi
docker network inspect edge >/dev/null 2>&1 || die "docker network 'edge' does not exist (docker network create edge)"
docker compose config >/dev/null || die "docker compose config does not parse"

# 2. Remember the running images ----------------------------------------------------------------
say "remember previous images"
HAVE_PREVIOUS=0
running_image() {  # $1 = service; prints the image id of its container, or nothing
  local cid
  cid="$(docker compose ps -q "$1" 2>/dev/null || true)"
  [ -n "$cid" ] && docker inspect -f '{{.Image}}' "$cid" 2>/dev/null || true
}
prev_server="$(running_image server)"
prev_crawler="$(running_image crawler)"
if [ -z "$prev_server" ] && docker image inspect "$SERVER_IMAGE" >/dev/null 2>&1; then
  prev_server="$SERVER_IMAGE"    # nothing running: fall back to the last local image
fi
if [ -n "$prev_server" ]; then
  docker tag "$prev_server" "$ROLLBACK_SERVER"
  if [ -n "$prev_crawler" ]; then docker tag "$prev_crawler" "$ROLLBACK_CRAWLER"; fi
  HAVE_PREVIOUS=1
else
  echo "no previous image (first deployment): rollback is not possible"
fi

STARTED=0
FINISHED=0
rollback() {
  say "rollback"
  if [ "$HAVE_PREVIOUS" = 1 ]; then
    docker tag "$ROLLBACK_SERVER" "$SERVER_IMAGE"
    if docker image inspect "$ROLLBACK_CRAWLER" >/dev/null 2>&1; then
      docker tag "$ROLLBACK_CRAWLER" "$CRAWLER_IMAGE"
    fi
    docker compose up -d --no-build || true
    echo "previous images restarted (data is NOT rolled back)"
  else
    docker compose stop || true
    echo "no previous image; containers stopped"
  fi
}
on_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ] && [ "$STARTED" = 1 ] && [ "$FINISHED" = 0 ]; then
    rollback
  fi
}
trap on_exit EXIT

# 3. Code ---------------------------------------------------------------------------------------
if [ "${SKIP_PULL:-0}" != 1 ] && [ -d .git ]; then
  say "git pull --ff-only"
  git pull --ff-only
fi
REV="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"

# 4. Images -----------------------------------------------------------------------------------------
say "images (IMAGE_SOURCE=$IMAGE_SOURCE, checkout revision $REV)"
case "$IMAGE_SOURCE" in
  load)  { [ -n "${IMAGE_FILE:-}" ] && [ -f "$IMAGE_FILE" ]; } || die "IMAGE_FILE must name the CI artifact file (smeargle-images.tar.gz)"
         docker load -i "$IMAGE_FILE" ;;
  pull)  docker compose pull ;;
  build) docker compose build ;;
  *)     die "IMAGE_SOURCE must be load, pull or build" ;;
esac
docker tag "$SERVER_IMAGE" "smeargle:$REV"
docker tag "$CRAWLER_IMAGE" "smeargle-crawler:$REV"

# Old revision tags: keep current, rollback and the newest KEEP_REVISIONS others.
prune_tags() {  # $1 = repository
  docker image ls "$1" --format '{{.Tag}}' \
    | grep -v -x -e latest -e rollback -e "$REV" -e '<none>' \
    | tail -n +"$((KEEP_REVISIONS + 1))" \
    | while read -r tag; do docker image rm "$1:$tag" >/dev/null 2>&1 || true; done || true
}
prune_tags smeargle
prune_tags smeargle-crawler

# 6. Start ----------------------------------------------------------------------------------------------
say "start"
STARTED=1
docker compose up -d --no-build

# 7. Wait for health --------------------------------------------------------------------------------------
say "wait for healthy (max ${HEALTH_TIMEOUT}s)"
CID="$(docker compose ps -q server)"
[ -n "$CID" ] || die "server container not found"
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
status=starting
while [ "$(date +%s)" -lt "$deadline" ]; do
  status="$(docker inspect -f '{{.State.Health.Status}}' "$CID" 2>/dev/null || echo unknown)"
  [ "$status" = healthy ] && break
  sleep 3
done
if [ "$status" != healthy ]; then
  docker compose logs --tail 40 server || true
  die "server did not become healthy (last status: $status)"
fi

crawler_state="$(docker inspect -f '{{.State.Status}}' "$(docker compose ps -q crawler)" 2>/dev/null || echo unknown)"
[ "$crawler_state" = running ] || echo "WARN  crawler is $crawler_state (check: docker compose logs crawler)" >&2

FINISHED=1
say "done: smeargle $REV is healthy"
