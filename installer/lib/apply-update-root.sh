#!/bin/sh
# SPDX-License-Identifier: MIT
# Device-side non-destructive incremental update helper (BusyBox-compatible).
#
# Runs inside the RAM maintenance shell (served over HTTP by installer/update.py)
# or offline against staged directories (--root-dir / --boot-store-dir) in tests.
#
# Guarantees:
#   - NEVER touches GPT, NEVER wipes userdata, NEVER formats linux_root/linux_boot.
#   - NEVER modifies /home, /etc/shadow, /etc/passwd, /etc/fstab, /etc/machine-id,
#     /etc/liuqin-slpi-disabled, /var/lib/liuqin-private or /var/lib/liuqin-sensors.
#   - Preserves existing /usr/lib/modules/<old> alongside /usr/lib/modules/<new>.
#   - In dual-boot (LIUQIN_BOOT present with registry.json), updates only
#     systems/fedora/boot.img + registry.json + SHA256SUMS while preserving and
#     re-verifying systems/hyperos/boot.img.
set -eu

BB=/bin/busybox
[ -x "$BB" ] || BB=$(command -v busybox 2>/dev/null || true)
PARTITION_BYTES=201326592

die() { printf 'liuqin-update: ERROR: %s\n' "$*" >&2; exit 1; }
say() { printf 'liuqin-update: %s\n' "$*"; }

sha256_of() {
	if [ -n "$BB" ]; then
		"$BB" sha256sum "$1" | "$BB" cut -d' ' -f1
	else
		sha256sum "$1" | cut -d' ' -f1
	fi
}

size_of() {
	if [ -n "$BB" ]; then
		"$BB" stat -c %s "$1"
	else
		stat -c %s "$1"
	fi
}

u32_at() {
	if [ -n "$BB" ]; then
		# shellcheck disable=SC2046
		set -- $(dd if="$1" bs=1 skip="$2" count=4 2>/dev/null | "$BB" od -An -tu1)
	elif [ -x /usr/bin/od ]; then
		# shellcheck disable=SC2046
		set -- $(dd if="$1" bs=1 skip="$2" count=4 2>/dev/null | /usr/bin/od -An -tu1)
	else
		# shellcheck disable=SC2046
		set -- $(dd if="$1" bs=1 skip="$2" count=4 2>/dev/null | od -An -tu1)
	fi
	[ "$#" = 4 ] || return 1
	printf '%s\n' "$(($1 + $2 * 256 + $3 * 65536 + $4 * 16777216))"
}

check_linux_boot_header() {
	magic=$(dd if="$1" bs=8 count=1 2>/dev/null | tr -d '\000')
	[ "$magic" = 'ANDROID!' ] || die "boot.img is not an Android boot image: $1"
	ver=$(u32_at "$1" 40) || die "unreadable boot header version: $1"
	[ "$ver" = 2 ] || die "expected Linux boot header v2, got v$ver"
	sz=$(size_of "$1")
	[ "$sz" -gt 0 ] && [ "$sz" -le "$PARTITION_BYTES" ] ||
		die "boot.img size ($sz) exceeds 192 MiB boot partition"
}

fetch_file() { # <url_or_path> <dest> <expected_sha256>
	case $1 in
	http://*)
		if [ -n "$BB" ]; then
			"$BB" wget -q -O "$2" "$1" || die "download failed: $1"
		else
			curl -fsSL -o "$2" "$1" || die "download failed: $1"
		fi
		;;
	/*)
		cp "$1" "$2" || die "copy failed: $1"
		;;
	*)
		die "unsupported source path/URL: $1"
		;;
	esac
	actual=$(sha256_of "$2")
	[ "$actual" = "$3" ] || die "checksum mismatch for $1 (expected $3, got $actual)"
}

check_tar_path_safe() { # <mode: modules|overlay|rpms> <kernel_release> <tar_file>
	mode=$1
	krel=$2
	tarfile=$3
	if [ -n "$BB" ]; then
		list=$("$BB" tar -tzf "$tarfile")
	else
		list=$(tar -tzf "$tarfile")
	fi
	[ -n "$list" ] || die "archive is empty: $tarfile"
	printf '%s\n' "$list" | while IFS= read -r raw; do
		p=${raw#./}
		p=${p%/}
		[ -n "$p" ] || continue
		case $p in
		/*|*../*|..|*/..) die "unsafe archive path: $raw" ;;
		esac
		if [ "$mode" = modules ]; then
			case $p in
			usr|usr/lib|usr/lib/modules|"usr/lib/modules/$krel"|"usr/lib/modules/$krel/"*) ;;
			*) die "modules archive path outside usr/lib/modules/$krel: $raw" ;;
			esac
		elif [ "$mode" = rpms ]; then
			case $p in
			rpms) ;;
			*.rpm|rpms/*.rpm)
				base=${p##*/}
				case $base in
				*/*) die "unexpected nested path in rpms archive: $raw" ;;
				liuqin-firmware*|LIUQIN-FIRMWARE*) die "forbidden firmware package in rpms archive: $raw" ;;
				esac
				;;
			*) die "unexpected entry in rpms archive: $raw" ;;
			esac
		else
			case $p in
			home|home/*|etc/shadow|etc/shadow-|etc/gshadow|etc/gshadow-|etc/passwd|etc/passwd-|etc/group|etc/group-|etc/fstab|etc/machine-id|etc/liuqin-slpi-disabled|var/lib/liuqin-private|var/lib/liuqin-private/*|var/lib/liuqin-sensors|var/lib/liuqin-sensors/*)
				die "overlay archive touches forbidden path: $raw"
				;;
			esac
		fi
	done
}

UPDATE_ID=
KERNEL_RELEASE=
MODULES_SRC=
MODULES_SHA=
RPMS_SRC=
RPMS_SHA=
RPM_CMD=
OVERLAY_SRC=
OVERLAY_SHA=
BOOT_SRC=
BOOT_SHA=
ROOT_DIR=
BOOT_STORE_DIR=
BOOT_A_DEV=

while [ "$#" -gt 0 ]; do
	case $1 in
	--update-id) UPDATE_ID=$2; shift 2 ;;
	--kernel-release) KERNEL_RELEASE=$2; shift 2 ;;
	--modules-url) MODULES_SRC=$2; shift 2 ;;
	--modules-sha256) MODULES_SHA=$2; shift 2 ;;
	--rpms-url) RPMS_SRC=$2; shift 2 ;;
	--rpms-sha256) RPMS_SHA=$2; shift 2 ;;
	--rpm-cmd) RPM_CMD=$2; shift 2 ;;
	--overlay-url) OVERLAY_SRC=$2; shift 2 ;;
	--overlay-sha256) OVERLAY_SHA=$2; shift 2 ;;
	--boot-url) BOOT_SRC=$2; shift 2 ;;
	--boot-sha256) BOOT_SHA=$2; shift 2 ;;
	--root-dir) ROOT_DIR=$2; shift 2 ;;
	--boot-store-dir) BOOT_STORE_DIR=$2; shift 2 ;;
	--boot-a-dev) BOOT_A_DEV=$2; shift 2 ;;
	*) die "unknown argument: $1" ;;
	esac
done

[ -n "$UPDATE_ID" ] || die "--update-id is required"
case $UPDATE_ID in *[!A-Za-z0-9._-]*) die "invalid --update-id: $UPDATE_ID" ;; esac

if [ -n "$MODULES_SRC" ]; then
	[ -n "$MODULES_SHA" ] || die "--modules-sha256 required with --modules-url"
	[ -n "$KERNEL_RELEASE" ] || die "--kernel-release required with --modules-url"
fi
if [ -n "$RPMS_SRC" ]; then
	[ -n "$RPMS_SHA" ] || die "--rpms-sha256 required with --rpms-url"
fi
if [ -n "$OVERLAY_SRC" ]; then
	[ -n "$OVERLAY_SHA" ] || die "--overlay-sha256 required with --overlay-url"
fi
if [ -n "$BOOT_SRC" ]; then
	[ -n "$BOOT_SHA" ] || die "--boot-sha256 required with --boot-url"
fi

WORK=$(mktemp -d /tmp/liuqin-upd.XXXXXX 2>/dev/null || mktemp -d /run/liuqin-upd.XXXXXX)
MOUNTED_ROOT=0
MOUNTED_STORE=0
BOUND_CHROOT=0

cleanup() {
	if [ "$BOUND_CHROOT" = 1 ]; then
		for m in sys proc dev; do
			umount "$ROOT_DIR/$m" 2>/dev/null || true
		done
	fi
	if [ "$MOUNTED_STORE" = 1 ]; then
		umount "$BOOT_STORE_DIR" 2>/dev/null || true
	fi
	if [ "$MOUNTED_ROOT" = 1 ]; then
		umount "$ROOT_DIR" 2>/dev/null || true
	fi
	rm -rf "$WORK" 2>/dev/null || true
}
trap cleanup EXIT HUP INT TERM

# Locate and mount existing LIUQIN_ROOT (never format!)
if [ -z "$ROOT_DIR" ]; then
	root_dev=/dev/disk/by-label/LIUQIN_ROOT
	[ -b "$root_dev" ] || root_dev=/dev/disk/by-partlabel/linux_root
	[ -b "$root_dev" ] || die "existing LIUQIN_ROOT / linux_root partition not found"
	ROOT_DIR="$WORK/mnt-root"
	mkdir -p "$ROOT_DIR"
	mount -t ext4 "$root_dev" "$ROOT_DIR" || die "cannot mount existing root $root_dev"
	MOUNTED_ROOT=1
fi

[ -f "$ROOT_DIR/etc/os-release" ] || die "target root does not look like an installed Fedora system"

# Detect dual-boot store if present
LAYOUT=linux-only
if [ -n "$BOOT_STORE_DIR" ]; then
	[ -f "$BOOT_STORE_DIR/registry.json" ] && LAYOUT=dual-boot
else
	store_dev=/dev/disk/by-label/LIUQIN_BOOT
	[ -b "$store_dev" ] || store_dev=/dev/disk/by-partlabel/linux_boot
	if [ -b "$store_dev" ]; then
		BOOT_STORE_DIR="$WORK/mnt-store"
		mkdir -p "$BOOT_STORE_DIR"
		mount -t ext4 "$store_dev" "$BOOT_STORE_DIR" || die "cannot mount $store_dev"
		MOUNTED_STORE=1
		if [ -f "$BOOT_STORE_DIR/registry.json" ]; then
			LAYOUT=dual-boot
		fi
	fi
fi
say "LAYOUT=$LAYOUT"

# Inspect boot_a header version when available (helps caller avoid overwriting HyperOS in dual-boot)
BOOT_A_VER=unknown
if [ -z "$BOOT_A_DEV" ] && [ -b /dev/disk/by-partlabel/boot_a ]; then
	BOOT_A_DEV=/dev/disk/by-partlabel/boot_a
fi
if [ -n "$BOOT_A_DEV" ] && [ -r "$BOOT_A_DEV" ]; then
	magic=$(dd if="$BOOT_A_DEV" bs=8 count=1 2>/dev/null | tr -d '\000' || true)
	if [ "$magic" = 'ANDROID!' ]; then
		BOOT_A_VER=$(u32_at "$BOOT_A_DEV" 40 || printf 'unknown')
	fi
fi
say "BOOT_A_HEADER_VERSION=$BOOT_A_VER"

STATE_DIR="$ROOT_DIR/var/lib/liuqin-updates/$UPDATE_ID"
BACKUP_DIR="$STATE_DIR/backup"
mkdir -p "$BACKUP_DIR"

# 1. Install paired kernel modules (preserving existing module directories)
if [ -n "$MODULES_SRC" ]; then
	mod_tar="$WORK/kernel-modules.tar.gz"
	fetch_file "$MODULES_SRC" "$mod_tar" "$MODULES_SHA"
	check_tar_path_safe modules "$KERNEL_RELEASE" "$mod_tar"
	if [ -d "$ROOT_DIR/usr/lib/modules/$KERNEL_RELEASE" ]; then
		say "Replacing existing module directory for $KERNEL_RELEASE (backup kept)"
		rm -rf "$BACKUP_DIR/modules-$KERNEL_RELEASE"
		mv "$ROOT_DIR/usr/lib/modules/$KERNEL_RELEASE" "$BACKUP_DIR/modules-$KERNEL_RELEASE"
	fi
	if [ -n "$BB" ]; then
		"$BB" tar -xzf "$mod_tar" -C "$ROOT_DIR"
	else
		tar -xzf "$mod_tar" -C "$ROOT_DIR"
	fi
	[ -d "$ROOT_DIR/usr/lib/modules/$KERNEL_RELEASE" ] ||
		die "modules extraction did not create usr/lib/modules/$KERNEL_RELEASE"
	say "MODULES_INSTALLED=$KERNEL_RELEASE"
fi

# 1.5. Install optional RPM updates (before rootfs overlay so overlay versionlock/configs take final effect)
if [ -n "$RPMS_SRC" ]; then
	rpms_tar="$WORK/rpm-updates.tar.gz"
	fetch_file "$RPMS_SRC" "$rpms_tar" "$RPMS_SHA"
	check_tar_path_safe rpms "" "$rpms_tar"
	rpm_unpack="$WORK/rpms-unpack"
	rpm_stage="$STATE_DIR/rpms"
	mkdir -p "$rpm_unpack" "$rpm_stage"
	if [ -n "$BB" ]; then
		"$BB" tar -xzf "$rpms_tar" -C "$rpm_unpack"
	else
		tar -xzf "$rpms_tar" -C "$rpm_unpack"
	fi
	rm -f "$rpm_stage"/*.rpm
	find "$rpm_unpack" -type f -name '*.rpm' -exec cp {} "$rpm_stage/" \;
	set -- "$rpm_stage"/*.rpm
	[ -f "$1" ] || die "rpm-updates archive yielded no .rpm files"
	if [ -n "$RPM_CMD" ]; then
		"$RPM_CMD" -qa --qf '%{NAME}\t%{NEVRA}\n' >"$BACKUP_DIR/rpm-before.tsv" 2>/dev/null || true
		"$RPM_CMD" -Uvh --nosignature "$@" || die "RPM update failed via $RPM_CMD"
	else
		[ -x "$ROOT_DIR/usr/bin/rpm" ] || die "target root lacks /usr/bin/rpm"
		for m in dev proc sys; do
			mkdir -p "$ROOT_DIR/$m"
			mount --bind "/$m" "$ROOT_DIR/$m" || die "cannot bind-mount /$m into target root"
		done
		BOUND_CHROOT=1
		chroot "$ROOT_DIR" /usr/bin/rpm -qa --qf '%{NAME}\t%{NEVRA}\n' >"$BACKUP_DIR/rpm-before.tsv" 2>/dev/null || true
		chroot "$ROOT_DIR" /bin/sh -eu -c 'rpm -Uvh --nosignature "$@"' sh "/var/lib/liuqin-updates/$UPDATE_ID/rpms"/*.rpm ||
			die "chroot rpm -Uvh failed"
		for m in sys proc dev; do
			umount "$ROOT_DIR/$m" 2>/dev/null || true
		done
		BOUND_CHROOT=0
	fi
	say "RPMS_INSTALLED=yes"
fi

# 2. Apply optional rootfs overlay with per-file backup
if [ -n "$OVERLAY_SRC" ]; then
	ovl_tar="$WORK/rootfs-overlay.tar.gz"
	fetch_file "$OVERLAY_SRC" "$ovl_tar" "$OVERLAY_SHA"
	check_tar_path_safe overlay "" "$ovl_tar"
	if [ -n "$BB" ]; then
		members=$("$BB" tar -tzf "$ovl_tar")
	else
		members=$(tar -tzf "$ovl_tar")
	fi
	mkdir -p "$BACKUP_DIR/overlay"
	printf '%s\n' "$members" | while IFS= read -r raw; do
		p=${raw#./}
		p=${p%/}
		[ -n "$p" ] || continue
		if [ -f "$ROOT_DIR/$p" ] || [ -L "$ROOT_DIR/$p" ]; then
			mkdir -p "$BACKUP_DIR/overlay/$(dirname "$p")"
			cp -a "$ROOT_DIR/$p" "$BACKUP_DIR/overlay/$p"
		fi
	done
	if [ -n "$BB" ]; then
		"$BB" tar -xzf "$ovl_tar" -C "$ROOT_DIR"
	else
		tar -xzf "$ovl_tar" -C "$ROOT_DIR"
	fi
	say "OVERLAY_APPLIED=yes"
fi

# 3. Update dual-boot store (LIUQIN_BOOT) Fedora entry while leaving HyperOS intact
if [ "$LAYOUT" = dual-boot ] && [ -n "$BOOT_SRC" ]; then
	new_boot="$WORK/fedora-boot.img"
	fetch_file "$BOOT_SRC" "$new_boot" "$BOOT_SHA"
	check_linux_boot_header "$new_boot"
	new_bytes=$(size_of "$new_boot")

	# Locate and verify existing HyperOS boot image so we never disturb it
	hyperos_img="$BOOT_STORE_DIR/systems/hyperos/boot.img"
	[ -f "$hyperos_img" ] || die "dual-boot store missing systems/hyperos/boot.img"
	hyperos_sha=$(sha256_of "$hyperos_img")
	hyperos_bytes=$(size_of "$hyperos_img")
	hyperos_ver=$(u32_at "$hyperos_img" 40) || die "cannot read HyperOS boot header version"
	if [ -f "$BOOT_STORE_DIR/SHA256SUMS" ]; then
		expected_h=$(awk '$2=="systems/hyperos/boot.img"{print $1; exit}' "$BOOT_STORE_DIR/SHA256SUMS")
		if [ -n "$expected_h" ] && [ "$expected_h" != "$hyperos_sha" ]; then
			die "existing systems/hyperos/boot.img failed SHA256SUMS check before update"
		fi
	fi

	# Back up previous Fedora store entry
	tx_bkp="$BOOT_STORE_DIR/transactions/backup-$UPDATE_ID"
	mkdir -p "$tx_bkp"
	for f in systems/fedora/boot.img registry.json SHA256SUMS; do
		if [ -f "$BOOT_STORE_DIR/$f" ]; then
			mkdir -p "$tx_bkp/$(dirname "$f")"
			cp "$BOOT_STORE_DIR/$f" "$tx_bkp/$f"
		fi
	done

	mkdir -p "$BOOT_STORE_DIR/systems/fedora"
	cp "$new_boot" "$BOOT_STORE_DIR/systems/fedora/boot.img.tmp"
	chmod 0644 "$BOOT_STORE_DIR/systems/fedora/boot.img.tmp"
	mv "$BOOT_STORE_DIR/systems/fedora/boot.img.tmp" "$BOOT_STORE_DIR/systems/fedora/boot.img"
	[ "$(sha256_of "$BOOT_STORE_DIR/systems/fedora/boot.img")" = "$BOOT_SHA" ] ||
		die "readback sha256 mismatch for LIUQIN_BOOT/systems/fedora/boot.img"

	# Rewrite registry.json + SHA256SUMS atomically, preserving default_id if hyperos
	default_id=fedora
	if grep -q '"default_id"[[:space:]]*:[[:space:]]*"hyperos"' "$BOOT_STORE_DIR/registry.json" 2>/dev/null; then
		default_id=hyperos
	fi
	{
		printf '{\n'
		printf '  "schema_version": 1,\n'
		printf '  "default_id": "%s",\n' "$default_id"
		printf '  "systems": [\n'
		printf '    {\n'
		printf '      "id": "fedora",\n'
		printf '      "name": "Fedora 45",\n'
		printf '      "type": "linux",\n'
		printf '      "partition": "linux_root",\n'
		printf '      "filesystem": "ext4",\n'
		printf '      "image": "systems/fedora/boot.img",\n'
		printf '      "boot_sha256": "%s",\n' "$BOOT_SHA"
		printf '      "boot_bytes": %s,\n' "$new_bytes"
		printf '      "header_version": 2\n'
		printf '    },\n'
		printf '    {\n'
		printf '      "id": "hyperos",\n'
		printf '      "name": "HyperOS",\n'
		printf '      "type": "android",\n'
		printf '      "partition": "userdata",\n'
		printf '      "filesystem": "f2fs",\n'
		printf '      "image": "systems/hyperos/boot.img",\n'
		printf '      "boot_sha256": "%s",\n' "$hyperos_sha"
		printf '      "boot_bytes": %s,\n' "$hyperos_bytes"
		printf '      "header_version": %s\n' "$hyperos_ver"
		printf '    }\n'
		printf '  ]\n'
		printf '}\n'
	} >"$BOOT_STORE_DIR/registry.json.tmp"
	chmod 0644 "$BOOT_STORE_DIR/registry.json.tmp"
	mv "$BOOT_STORE_DIR/registry.json.tmp" "$BOOT_STORE_DIR/registry.json"

	{
		printf '%s  systems/fedora/boot.img\n' "$BOOT_SHA"
		printf '%s  systems/hyperos/boot.img\n' "$hyperos_sha"
	} >"$BOOT_STORE_DIR/SHA256SUMS.tmp"
	chmod 0644 "$BOOT_STORE_DIR/SHA256SUMS.tmp"
	mv "$BOOT_STORE_DIR/SHA256SUMS.tmp" "$BOOT_STORE_DIR/SHA256SUMS"

	# Final verification that HyperOS image was never modified
	[ "$(sha256_of "$hyperos_img")" = "$hyperos_sha" ] ||
		die "HyperOS boot.img changed unexpectedly"
	say "DUAL_BOOT_STORE_UPDATED=yes"
fi

{
	printf '{\n'
	printf '  "format": "liuqin-update-receipt/1",\n'
	printf '  "update_id": "%s",\n' "$UPDATE_ID"
	printf '  "layout": "%s",\n' "$LAYOUT"
	printf '  "kernel_release": "%s",\n' "$KERNEL_RELEASE"
	printf '  "boot_sha256": "%s",\n' "$BOOT_SHA"
	printf '  "modules_sha256": "%s",\n' "$MODULES_SHA"
	printf '  "rpms_sha256": "%s",\n' "$RPMS_SHA"
	printf '  "overlay_sha256": "%s"\n' "$OVERLAY_SHA"
	printf '}\n'
} >"$STATE_DIR/receipt.json"

sync
say "UPDATE_ROOT_APPLIED"
