#!/bin/sh
# Build the pinned k6 source for this host. macOS needs Go 1.27 to use the Mock CA
# without changing the keychain. Linux can also use the official k6 from make smoke-tools.
set -eu
cd "$(dirname "$0")/.."
commit=dd9395906d48437a8d7ab53e309afa47ad8d67e0
case "$(uname -s)" in
  Darwin) target_os=darwin ;;
  Linux) target_os=linux ;;
  *) echo "Unsupported OS" >&2; exit 1 ;;
esac
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=amd64 ;;
  *) echo "Unsupported architecture" >&2; exit 1 ;;
esac

out="$PWD/.local/bin/go1.27"
mkdir -p "$out"
build=$(cat <<'BUILD'
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  git clone -q --depth 1 --branch v2.4.0 https://github.com/grafana/k6.git "$work/k6"
  cd "$work/k6"
  actual=$(git rev-parse HEAD)
  if [ "$actual" != "$1" ]; then
    echo "k6 v2.4.0 tag moved to $actual, expected $1" >&2
    exit 1
  fi
  CGO_ENABLED=0 GOOS="$2" GOARCH="$3" GOTOOLCHAIN=local "$4" build -mod=vendor \
    -trimpath -ldflags "-s -w" -o "$5/k6" .
BUILD
)
go_bin=${GO_BIN:-go}
if [ "$(GOTOOLCHAIN=local "$go_bin" env GOVERSION 2>/dev/null || true)" = go1.27.5 ]; then
  sh -eu -c "$build" build "$commit" "$target_os" "$arch" "$go_bin" "$out"
else
  docker run --rm -v "$out:/out" golang:1.27.5 \
    sh -eu -c "$build" build "$commit" "$target_os" "$arch" go /out
fi
"$out/k6" version
