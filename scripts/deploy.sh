#!/usr/bin/env bash
# Deploy prebuilt images of one commit on main. Installed on the server as
# /usr/local/sbin/drv-deploy and run as the forced command of the CI SSH key:
# the SHA is the SSH command, the short-lived GHCR token is the first line of stdin.
set -euo pipefail

REPO=${DRV_REPO:-/root/workspace/we-are-drv}
BACKUPS=${DRV_BACKUPS:-/var/backups/we-are-drv}
LOCK=${DRV_LOCK:-/run/lock/drv-deploy.lock}
REGISTRY=ghcr.io/moogoo78/we-are-drv
VOLUME=we-are-drv_apidata
KEEP=14

die() { echo "deploy: $*" >&2; exit 1; }

SHA=${SSH_ORIGINAL_COMMAND:-${1:-}}
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || die "expected a full commit SHA"
IFS= read -r -t 30 token || die "expected a registry token on stdin"

umask 077
exec 9>"$LOCK"
flock -n 9 || die "another deploy is running"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Only commits already on main. Fetching does not touch the working tree.
git -C "$REPO" fetch -q origin main
git -C "$REPO" merge-base --is-ancestor "$SHA" origin/main || die "$SHA is not on main"
git -C "$REPO" archive "$SHA" docker-compose.yml compose.traefik.yml compose.deploy.yml | tar -x -C "$tmp"

compose() {
  docker compose -p we-are-drv --project-directory "$REPO" --env-file "$REPO/.env" \
    -f "$tmp/docker-compose.yml" -f "$tmp/compose.traefik.yml" -f "$tmp/compose.deploy.yml" "$@"
}
start() { WEB_IMAGE=$1 API_IMAGE=$2 compose up -d --no-build --pull never --wait --wait-timeout 120; }
check() {
  local path
  for path in / /portal /api/batches; do
    curl -fsS -m 10 --retry 10 --retry-delay 2 --retry-all-errors -o /dev/null "http://127.0.0.1:8020$path" || return 1
  done
}

echo "Pulling images for $SHA"
mkdir "$tmp/docker"
printf '%s' "$token" | docker --config "$tmp/docker" login ghcr.io -u github-actions --password-stdin >/dev/null
unset token
web=$REGISTRY:$SHA api=$REGISTRY-api:$SHA
docker --config "$tmp/docker" pull -q "$web"
docker --config "$tmp/docker" pull -q "$api"

# Keep the running images reachable for rollback.
rollback=yes
for name in we-are-drv we-are-drv-api; do
  if id=$(docker inspect -f '{{.Image}}' "$name" 2>/dev/null); then
    docker tag "$id" "$name:previous"
  else
    rollback=no
  fi
done

echo "Backing up the database"
docker volume inspect "$VOLUME" >/dev/null || die "volume $VOLUME not found"
mkdir -p "$BACKUPS"
backup=$BACKUPS/drv-$(date -u +%Y%m%dT%H%M%SZ)-${SHA:0:7}.sqlite3
docker run --rm -i --network none -u app --entrypoint python -v "$VOLUME:/app/data" "$api" - >"$backup.part" <<'PY'
import os, shutil, sqlite3, sys, tempfile
path = "/app/data/drv.sqlite3"
if not os.path.exists(path):
    sys.exit("database not found")
with tempfile.TemporaryDirectory() as d:
    copy = os.path.join(d, "backup.sqlite3")
    src, dst = sqlite3.connect(path), sqlite3.connect(copy)
    src.backup(dst)
    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        sys.exit("backup failed its integrity check")
    dst.close()
    with open(copy, "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer)
PY
[[ -s $backup.part ]] || die "backup is empty"
mv "$backup.part" "$backup"
echo "Saved $backup"

echo "Restarting"
if ! { start "$web" "$api" && check; }; then
  # Actions logs are public, so keep the API log (may hold personal data) on the server.
  docker logs --tail 200 we-are-drv-api >"$BACKUPS/last-failure.log" 2>&1 || true
  echo "API log saved to $BACKUPS/last-failure.log on the server" >&2
  [[ $rollback == yes ]] || die "failed, and there was no previous version to restore"
  echo "Failed; restoring the previous images" >&2
  if ! { start we-are-drv:previous we-are-drv-api:previous && check; }; then
    die "ROLLBACK FAILED; the site may be down"
  fi
  die "$SHA failed its checks; the previous version is running again"
fi

# Tidy up: old backups, and images from earlier deploys (:previous is kept).
find "$BACKUPS" -maxdepth 1 -name 'drv-*.sqlite3' -printf '%f\n' | sort -r | tail -n +$((KEEP + 1)) |
  while IFS= read -r old; do rm -f -- "$BACKUPS/$old"; done
for repo in "$REGISTRY" "$REGISTRY-api"; do
  docker image ls "$repo" --format '{{.Repository}}:{{.Tag}}' | { grep -v ":$SHA\$" || true; } |
    xargs -r docker image rm >/dev/null || true
done
echo "Deployed $SHA"
