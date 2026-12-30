#!/bin/sh
# Only render the pinned gateway chart. Never install it.
set -eu
cd "$(dirname "$0")/.."
mkdir -p bin
archive=bin/llm-d-router-v1.1.0.tar.gz
tmp=$(mktemp -d "$PWD/bin/router.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
if ! test -f "$archive"; then
  curl -q --proto '=https' -fsS --retry 3 --max-time 90 \
    https://codeload.github.com/llm-d/llm-d-router/tar.gz/refs/tags/v1.1.0 -o "$tmp/router.tar.gz"
  mv "$tmp/router.tar.gz" "$archive"
fi
python3 - "$archive" <<'PY'
import hashlib,sys
if hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest() != "dac6ccad55a7517496c3365f9e7480a699b914c80c0cf50b1f6776f6aeaf4626":
    sys.exit("router archive checksum mismatch")
PY
tar -xzf "$archive" -C "$tmp" llm-d-router-1.1.0/config/charts
chart="$tmp/llm-d-router-1.1.0/config/charts/llm-d-router-gateway"
helm dependency build --skip-refresh "$chart" >/dev/null
helm template dense "$chart" --namespace lab --values config/router/values.yaml > "$tmp/rendered.yaml"
for key in 'kind: HTTPRoute' 'kind: InferencePool' 'FailClose' 'prefix-cache-scorer' 'load-aware-scorer' 'sha256:66cac0fba6de24a582e3cc8b1bd5d4b803da8dbfcb78aec08fb1192faff60940'; do
  grep -Fq "$key" "$tmp/rendered.yaml" || { echo "missing $key" >&2; exit 1; }
done
helm template dense "$chart" --namespace lab --values config/router/values.yaml --values config/router/load-only.yaml > "$tmp/control.yaml"
if grep -Fq 'prefix-cache-scorer' "$tmp/control.yaml"; then echo 'control includes prefix affinity' >&2; exit 1; fi
grep -Fq 'load-aware-scorer' "$tmp/control.yaml"
mv "$tmp/control.yaml" bin/load-only.yaml
mv "$tmp/rendered.yaml" bin/router.yaml
echo 'Rendered offline in bin/router.yaml'
