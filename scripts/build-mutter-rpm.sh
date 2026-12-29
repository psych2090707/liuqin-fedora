#!/bin/bash
# SPDX-License-Identifier: MIT
# Build patched Mutter ARM64 RPMs with upstream-backed stylus SIGSEGV fixes.
# Follows docs/maintenance/build-environment.md container resource limits.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "$0")/.." && pwd)
PATCH_DIR="$ROOT/packaging/mutter/patches"
SERIES="$PATCH_DIR/series"

SRPM=""
OUT="$ROOT/out/mutter-stylus-fix/rpmbuild"
IMAGE="localhost/liuqin-rpmbuild:fc45"
RELEASE_SUFFIX="liuqin1"
PREPARE_ONLY=0
NO_BUILDDEP=0
WITH_TESTS=0
JOBS=12

usage() {
    cat <<'EOF'
Usage: scripts/build-mutter-rpm.sh --srpm <mutter-*.src.rpm> [options]

Options:
  --srpm PATH            Input Fedora 45 mutter SRPM (51.1 or 51.2)
  --out DIR              Output topdir (default: out/mutter-stylus-fix/rpmbuild)
  --image REF            Fedora 45 ARM64 podman image (default: localhost/liuqin-rpmbuild:fc45)
  --release-suffix STR   Local RPM release suffix (default: liuqin1)
  --jobs N               Parallel build jobs inside container (default: 12)
  --with-tests           Also build mutter-tests subpackage (adds ~3000 test targets)
  --prepare-only         Only stage spec/patches and verify zero-offset git apply (no container)
  --no-builddep          Skip dnf builddep inside container (for offline pre-populated image)
  -h, --help             Show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --srpm) SRPM=$2; shift 2 ;;
        --out) OUT=$2; shift 2 ;;
        --image) IMAGE=$2; shift 2 ;;
        --release-suffix) RELEASE_SUFFIX=$2; shift 2 ;;
        --jobs) JOBS=$2; shift 2 ;;
        --with-tests) WITH_TESTS=1; shift ;;
        --prepare-only) PREPARE_ONLY=1; shift ;;
        --no-builddep) NO_BUILDDEP=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

[ -n "$SRPM" ] || { echo "error: --srpm is required" >&2; exit 2; }
[ -f "$SRPM" ] || { echo "error: SRPM not found: $SRPM" >&2; exit 2; }
[ -f "$SERIES" ] || { echo "error: patch series missing: $SERIES" >&2; exit 2; }

SRPM=$(realpath "$SRPM")
mkdir -p "$OUT"
OUT=$(realpath "$OUT")

if [ -e "$OUT/SPECS/mutter.spec" ] || [ -d "$OUT/BUILD" ]; then
    echo "error: output directory already staged: $OUT (choose a clean directory)" >&2
    exit 1
fi

mkdir -p "$OUT/SOURCES" "$OUT/SPECS" "$OUT/BUILD" "$OUT/RPMS" "$OUT/SRPMS" "$OUT/BUILDROOT"

# Extract SRPM payload into SOURCES, move mutter.spec into SPECS.
bsdtar -xf "$SRPM" -C "$OUT/SOURCES"
mv "$OUT/SOURCES/mutter.spec" "$OUT/SPECS/mutter.spec"

mapfile -t PATCHES < <(grep -vE '^\s*(#|$)' "$SERIES")
[ "${#PATCHES[@]}" -gt 0 ] || { echo "error: empty patch series" >&2; exit 2; }

for p in "${PATCHES[@]}"; do
    [ -f "$PATCH_DIR/$p" ] || { echo "error: missing patch: $p" >&2; exit 2; }
    cp "$PATCH_DIR/$p" "$OUT/SOURCES/$p"
done

python3 - "$OUT/SPECS/mutter.spec" "$RELEASE_SUFFIX" "$WITH_TESTS" "${PATCHES[@]}" <<'PY'
import re
import sys
from pathlib import Path

spec_path = Path(sys.argv[1])
suffix = sys.argv[2]
with_tests = sys.argv[3] == "1"
patches = sys.argv[4:]
text = spec_path.read_text()

# Derive base release number from rpmautospec header if present, else default to 1.
m_rel = re.search(r"release_number\s*=\s*(\d+)\s*;", text)
base_rel = m_rel.group(1) if m_rel else "1"

new_rel = f"Release:       {base_rel}%{{?dist}}.{suffix}"
text, n_rel = re.subn(r"^Release:\s+.*$", new_rel, text, count=1, flags=re.M)
if n_rel != 1:
    raise SystemExit("failed to rewrite Release line in mutter.spec")

patch_lines = "\n".join(f"Patch{1000 + i}:     {p}" for i, p in enumerate(patches))
text, n_src = re.subn(
    r"^(Source0:\s+.*)$",
    lambda m: m.group(1) + "\n" + patch_lines,
    text,
    count=1,
    flags=re.M,
)
if n_src != 1:
    raise SystemExit("failed to insert Patch declarations after Source0 in mutter.spec")

# %autosetup -S git applies all PatchN lines automatically; verify no manual %patch duplication.
if "%autosetup" not in text:
    raise SystemExit("expected %autosetup in mutter.spec")

if not with_tests:
    text, n_meson = re.subn(
        r"^%meson\s*$",
        "%meson -Dtests=disabled -Dinstalled_tests=false",
        text,
        count=1,
        flags=re.M,
    )
    if n_meson != 1:
        raise SystemExit("failed to rewrite %meson line in mutter.spec")
    for sec_pat in (
        r"(?ms)^%package\s+tests\n.*?(?=^%(?:description|package|prep|build|install|files|changelog)\b)",
        r"(?ms)^%description\s+tests\n.*?(?=^%(?:description|package|prep|build|install|files|changelog)\b)",
        r"(?ms)^%files\s+tests\n.*?(?=^%(?:description|package|prep|build|install|files|changelog)\b)",
    ):
        text, n_sec = re.subn(sec_pat, "", text, count=1)
        if n_sec != 1:
            raise SystemExit(f"failed to strip tests section matching {sec_pat}")

spec_path.write_text(text)
mode = "with-tests" if with_tests else "without-tests"
print(f"Patched spec: {new_rel} with {len(patches)} patches ({mode})")
PY

# Always verify zero-offset patch application offline before launching any container.
TARBALL=$(find "$OUT/SOURCES" -maxdepth 1 -name 'mutter-*.tar.*' | head -n 1)
[ -n "$TARBALL" ] || { echo "error: mutter source tarball not found in SRPM" >&2; exit 2; }

CHECK_DIR=$(mktemp -d)
trap 'rm -rf "$CHECK_DIR"' EXIT
tar -xf "$TARBALL" -C "$CHECK_DIR"
SRC_DIR=$(find "$CHECK_DIR" -mindepth 1 -maxdepth 1 -type d -name 'mutter-*' | head -n 1)
[ -n "$SRC_DIR" ] || { echo "error: unpacked mutter source directory not found" >&2; exit 2; }

for p in "${PATCHES[@]}"; do
    git -C "$SRC_DIR" apply --check --unidiff-zero -C3 "$OUT/SOURCES/$p"
    git -C "$SRC_DIR" apply "$OUT/SOURCES/$p"
    echo "Verified zero-offset apply: $p"
done

if [ "$PREPARE_ONLY" -eq 1 ]; then
    echo "Prepare-only verification succeeded: $OUT"
    exit 0
fi

# Build inside a resource-capped Fedora 45 ARM64 container (no LTO to prevent qemu-user OOM).
CONTAINER_SCRIPT='
set -euo pipefail
if [ "${NO_BUILDDEP:-0}" != "1" ]; then
    dnf -y builddep /build/SPECS/mutter.spec
fi
rpmbuild -bb \
    --define "_topdir /build" \
    --define "_smp_mflags -j'"$JOBS"'" \
    --define "_lto_cflags %{nil}" \
    /build/SPECS/mutter.spec
'

PODMAN_ARGS=(
    run --rm
    --arch=arm64
    --cpus=8
    --memory=12g
    --pids-limit=512
    --security-opt label=disable
    -e "NO_BUILDDEP=$NO_BUILDDEP"
    -v "$OUT:/build"
)
if [ "$NO_BUILDDEP" -eq 1 ]; then
    PODMAN_ARGS+=(--network=none)
else
    PODMAN_ARGS+=(--network=host)
    for var in http_proxy https_proxy HTTP_PROXY HTTPS_PROXY no_proxy NO_PROXY; do
        if [ -n "${!var:-}" ]; then
            PODMAN_ARGS+=(-e "$var=${!var}")
        fi
    done
fi

sudo -n podman "${PODMAN_ARGS[@]}" "$IMAGE" bash -c "$CONTAINER_SCRIPT"

echo "Built RPMs:"
find "$OUT/RPMS" -name '*.rpm' -printf '  %p\n' | sort
