#!/usr/bin/env bash
# Verify common.sh rejects a Docker-compatible Podman CLI before doing any work.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

cat > "$TMP/bin/docker" <<'FAKE_DOCKER'
#!/usr/bin/env bash
case "$*" in
  info)
    echo "Server: Podman Engine"
    exit 0
    ;;
  "version --format "*)
    echo '[{"Name":"Podman Engine"}]'
    exit 0
    ;;
  *)
    echo "Unexpected fake Docker invocation: $*" >&2
    exit 99
    ;;
esac
FAKE_DOCKER
chmod 700 "$TMP/bin/docker"

set +e
OUTPUT="$(PATH="$TMP/bin:/usr/bin:/bin" bash "$ROOT/1cproj/1c-server/common.sh" 2>&1)"
STATUS=$?
set -e

if [[ $STATUS -eq 0 ]]; then
  echo "FAIL: common.sh accepted a Podman-compatible CLI" >&2
  exit 1
fi
if ! grep -Eqi 'Podman' <<< "$OUTPUT"; then
  echo "FAIL: common.sh rejected the CLI without a Podman diagnostic" >&2
  printf '%s\n' "$OUTPUT" >&2
  exit 1
fi

echo "PASS: common.sh rejected Podman-compatible CLI"
