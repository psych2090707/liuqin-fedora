#!/bin/sh
# SPDX-License-Identifier: MIT
# Device-side installer step for Route 3 dual-boot: populate the dedicated
# linux_boot (LABEL=LIUQIN_BOOT) partition with Fedora and HyperOS boot images,
# registry.json and SHA256SUMS matching liuqin-recovery-daemon's exact schema.
#
#   install-dual-boot-store.sh --check fedora URL SHA256 BYTES hyperos URL SHA256 BYTES
#   install-dual-boot-store.sh MOUNT_DIR fedora URL SHA256 BYTES hyperos URL SHA256 BYTES
set -eu

BB=/bin/busybox
PARTITION_BYTES=201326592

die() { printf 'liuqin-install: %s\n' "$*" >&2; exit 1; }

u32_at() { # <file> <offset>
	# shellcheck disable=SC2046
	set -- $(dd if="$1" bs=1 skip="$2" count=4 2>/dev/null | od -An -tu1)
	[ "$#" = 4 ] || return 1
	printf '%s\n' "$(($1 + $2 * 256 + $3 * 65536 + $4 * 16777216))"
}

header_version() { # <image> <expected_type: linux|android>
	hv_magic=$(dd if="$1" bs=8 count=1 2>/dev/null | tr -d '\000')
	[ "$hv_magic" = 'ANDROID!' ] || die "dual-boot store: not an Android boot image: $1"
	hv_ver=$(u32_at "$1" 40) || die "dual-boot store: unreadable header version: $1"
	case $2 in
	linux)
		[ "$hv_ver" = 2 ] || die "dual-boot store: expected v2 boot image for Fedora, got v$hv_ver"
		;;
	android)
		case $hv_ver in 2|3|4) ;; *) die "dual-boot store: unsupported Android header v$hv_ver" ;; esac
		;;
	*) die "dual-boot store: unknown system type: $2" ;;
	esac
	printf '%s\n' "$hv_ver"
}

check_entry() { # <expected id> <id> <url> <sha256> <bytes>
	[ "$2" = "$1" ] || die "dual-boot store: expected $1 entry, got '$2'"
	case $3 in http://*) ;; *) die "dual-boot store: $1 URL is not http: $3" ;; esac
	case $4 in *[!0-9a-f]*|'') die "dual-boot store: invalid $1 sha256" ;; esac
	[ "${#4}" = 64 ] || die "dual-boot store: invalid $1 sha256 length"
	case $5 in ''|*[!0-9]*) die "dual-boot store: invalid $1 size" ;; esac
	[ "$5" -gt 0 ] && [ "$5" -le "$PARTITION_BYTES" ] ||
		die "dual-boot store: the $1 image ($5 bytes) does not fit the 192 MiB boot_a"
}

check_arguments() {
	[ "$#" = 8 ] || die 'usage: install-dual-boot-store.sh MOUNT_DIR|--check fedora URL SHA256 BYTES hyperos URL SHA256 BYTES'
	check_entry fedora "$1" "$2" "$3" "$4"
	check_entry hyperos "$5" "$6" "$7" "$8"
}

fetch_boot() { # <store> <id> <type> <url> <sha256> <bytes>
	fb_dir=$1/systems/$2
	$BB mkdir -p "$fb_dir"
	$BB wget -O "$fb_dir/boot.img" "$4"
	[ "$($BB stat -c %s "$fb_dir/boot.img")" = "$6" ] ||
		die "dual-boot store: $2 boot.img size mismatch"
	[ "$($BB sha256sum "$fb_dir/boot.img" | $BB cut -d' ' -f1)" = "$5" ] ||
		die "dual-boot store: $2 boot.img sha256 mismatch"
	header_version "$fb_dir/boot.img" "$3"
	$BB chmod 0644 "$fb_dir/boot.img"
}

[ "$#" -ge 1 ] || check_arguments
target=$1
shift
check_arguments "$@"
[ "$target" != --check ] || exit 0
case $target in /*) ;; *) die 'dual-boot store: mount directory must be absolute' ;; esac
[ -d "$target" ] || die "dual-boot store: mount directory missing: $target"

umask 022
$BB mkdir -p "$target/systems" "$target/transactions"
fedora_ver=$(fetch_boot "$target" fedora linux "$2" "$3" "$4")
hyperos_ver=$(fetch_boot "$target" hyperos android "$6" "$7" "$8")

{
	printf '{\n'
	printf '  "schema_version": 1,\n'
	printf '  "default_id": "fedora",\n'
	printf '  "systems": [\n'
	printf '    {\n'
	printf '      "id": "fedora",\n'
	printf '      "name": "Fedora 45",\n'
	printf '      "type": "linux",\n'
	printf '      "partition": "linux_root",\n'
	printf '      "filesystem": "ext4",\n'
	printf '      "image": "systems/fedora/boot.img",\n'
	printf '      "boot_sha256": "%s",\n' "$3"
	printf '      "boot_bytes": %s,\n' "$4"
	printf '      "header_version": %s\n' "$fedora_ver"
	printf '    },\n'
	printf '    {\n'
	printf '      "id": "hyperos",\n'
	printf '      "name": "HyperOS",\n'
	printf '      "type": "android",\n'
	printf '      "partition": "userdata",\n'
	printf '      "filesystem": "f2fs",\n'
	printf '      "image": "systems/hyperos/boot.img",\n'
	printf '      "boot_sha256": "%s",\n' "$7"
	printf '      "boot_bytes": %s,\n' "$8"
	printf '      "header_version": %s\n' "$hyperos_ver"
	printf '    }\n'
	printf '  ]\n'
	printf '}\n'
} >"$target/registry.json"

{
	printf '%s  systems/fedora/boot.img\n' "$3"
	printf '%s  systems/hyperos/boot.img\n' "$7"
} >"$target/SHA256SUMS"

$BB chmod 0644 "$target/registry.json" "$target/SHA256SUMS"
$BB sync
printf 'liuqin-install: DUAL_BOOT_STORE_READY\n'
