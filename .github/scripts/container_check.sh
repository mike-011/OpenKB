#!/usr/bin/env bash
# Builds and starts OpenKB CE the way docs/container.md says, and checks what a
# user relies on (#1005). Needs Docker with compose. Run from the root of a clone.
set -euo pipefail

work=$(mktemp -d)
compose=(docker compose --env-file "$work/env" -p openkb-ce-check)
export OPENKB_PORT=${OPENKB_PORT:-17566}
url="http://127.0.0.1:$OPENKB_PORT"
token="check-$RANDOM$RANDOM$RANDOM"
# compose.yaml reads .env of the folder; do not overwrite one that is there.
[ ! -e .env ] || { echo "There is a file .env here. Run this in a fresh clone."; exit 2; }
echo "OPENKB_API_TOKEN=$token" | tee .env > "$work/env"
finish() {
  status=$?
  [ "$status" = 0 ] || "${compose[@]}" logs --tail 80 || true
  "${compose[@]}" down --volumes --timeout 5 > /dev/null 2>&1 || true
  rm -rf .env "$work"
  exit "$status"
}
trap finish EXIT

fail() { echo "FAILED: $*"; exit 1; }
# status <expected> <curl arguments...>
status() {
  local expected=$1 got; shift
  got=$(curl -s -o "$work/body" -w '%{http_code}' --max-time 20 "$@") || true
  [ "$got" = "$expected" ] || fail "expected $expected, got $got: $* $(head -c 300 "$work/body")"
  echo "ok $expected: ${*: -1}"
}
api=(-H "Authorization: Bearer $token")

"${compose[@]}" build
"${compose[@]}" up -d --wait --wait-timeout 120 # until the health check passes

status 200 "$url/"
grep -q '<div id="root">' "$work/body" || fail "/ is not the web interface"
script=$(grep -o '/assets/[^"]*\.js' "$work/body" | head -1)
status 200 "$url$script"
status 401 "$url/api/v1/kbs"
status 200 "${api[@]}" "$url/api/v1/kbs"
status 400 "${api[@]}" -H "Host: other.example" "$url/api/v1/kbs"

# A knowledge base survives a new container, and the command line finds it.
status 200 "${api[@]}" -H "Content-Type: application/json" \
  -d '{"kb": "check", "model": "ollama_chat/test"}' "$url/api/v1/init"
"${compose[@]}" up -d --force-recreate --wait --wait-timeout 120
status 200 "${api[@]}" "$url/api/v1/kbs"
grep -q '"check"' "$work/body" || fail "the knowledge base is gone: $(cat "$work/body")"
"${compose[@]}" exec -T openkb openkb --kb-dir /data/kbs/check status > /dev/null \
  || fail "the command line does not find the knowledge base"
echo "ok: the knowledge base is still there"

"${compose[@]}" exec -T openkb python - << 'PY'
import os
from importlib.util import find_spec

from openkb.version import is_release_stamp, version_info

assert os.getuid() == 1000, "runs as root"
assert is_release_stamp(version_info()["build"]), f"no build stamp: {version_info()}"
missing = [name for name in ("boto3", "googleapiclient", "msal") if not find_spec(name)]
assert not missing, f"a connector is missing: {missing}"
print("ok: not root,", version_info())
PY

# Behind a proxy: only its name is allowed, and the health check passes all the same.
echo "OPENKB_ALLOWED_HOSTS=kb.example.org" >> .env
"${compose[@]}" up -d --wait --wait-timeout 120
status 200 "${api[@]}" -H "Host: kb.example.org" "$url/api/v1/kbs"
status 400 "${api[@]}" "$url/api/v1/kbs"

# Any user id can run it with a folder of its own (`docker run --user`).
mkdir "$work/data"
docker run --rm --user "$(id -u):$(id -g)" -v "$work/data:/data" openkb-ce \
  python -c "from openkb.config import kb_root_dir as root; root().mkdir(parents=True)"
[ -d "$work/data/kbs" ] || fail "a folder of the host cannot be used"

# Without a token the server must not listen to other computers.
if out=$(docker run --rm openkb-ce 2>&1); then fail "it runs without a token"; fi
grep -q "without OPENKB_API_TOKEN" <<< "$out" || fail "no reason given: $out"
echo "ok: refuses to run without a token"
docker image inspect openkb-ce --format 'size: {{.Size}} bytes'
