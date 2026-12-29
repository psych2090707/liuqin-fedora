#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Build compact Linux 7.3.7 Recovery kernel + liuqin_bootloader_panel.ko for liuqin Route 3.
set -euo pipefail
export LC_ALL=C

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PROJECT=$(cd -- "$HERE/../../.." && pwd)
KVER=${LIUQIN_REC_KVER:-7.3.7}
ARCHIVE=${LIUQIN_REC_ARCHIVE:-${LIUQIN_737_ARCHIVE:-$PROJECT/out/kernel-stable-upgrade/downloads/linux-${KVER}.tar.xz}}
WORK=${LIUQIN_REC_WORK:-/tmp/liuqin-recovery-${KVER}}
OUT=${LIUQIN_REC_OUT:-$PROJECT/out/dual-boot/build/kernel-${KVER}}
JOBS=${JOBS:-$(nproc)}

[ -f "$ARCHIVE" ] || { echo "missing archive: $ARCHIVE" >&2; exit 1; }

rm -rf "$WORK" "$OUT"
mkdir -p "$WORK/src" "$WORK/obj" "$WORK/touch" "$OUT"

echo "[1/5] Extracting Linux ${KVER}..."
tar -xJf "$ARCHIVE" --strip-components=1 -C "$WORK/src"

echo "[2/5] Applying project ${KVER} series + Recovery peripheral handoff patch..."
SERIES="$PROJECT/kernel/experiments/linux-${KVER}/patches/series"
while IFS= read -r name; do
    [[ -z $name || $name == \#* ]] && continue
    git -C "$WORK/src" apply "$PROJECT/kernel/experiments/linux-${KVER}/patches/$name"
done < "$SERIES"
git -C "$WORK/src" apply "$HERE/patches/0001-recovery-peripheral-handoff.patch"

echo "[3/5] Configuring compact Recovery ${KVER} kernel..."
cp "$PROJECT/kernel/experiments/linux-7.3.1/seed.config" "$WORK/obj/.config"
cp "$HERE/recovery.config" "$WORK/recovery.config"
(cd "$WORK/src" && scripts/kconfig/merge_config.sh -m -O "$WORK/obj" \
    "$WORK/obj/.config" "$WORK/recovery.config")
MAKE=(make -C "$WORK/src" O="$WORK/obj" ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- LOCALVERSION=)
"${MAKE[@]}" olddefconfig

echo "[4/5] Building Image, sm8475-xiaomi-liuqin.dtb, and modules_prepare (jobs=$JOBS)..."
nice -n 10 "${MAKE[@]}" -j"$JOBS" Image qcom/sm8475-xiaomi-liuqin.dtb modules_prepare

echo "[5/5] Building liuqin_bootloader_panel.ko..."
cp "$HERE/touch/liuqin_bootloader_panel.c" "$HERE/touch/Makefile" "$WORK/touch/"
if [ -f "$WORK/obj/vmlinux.symvers" ]; then
    cp "$WORK/obj/vmlinux.symvers" "$WORK/obj/Module.symvers"
fi
"${MAKE[@]}" M="$WORK/touch" modules
aarch64-linux-gnu-strip --strip-debug "$WORK/touch/liuqin_bootloader_panel.ko"

cp "$WORK/obj/arch/arm64/boot/Image" "$OUT/Image"
gzip -n -9 -c "$OUT/Image" > "$OUT/Image.gz"
cp "$WORK/obj/arch/arm64/boot/dts/qcom/sm8475-xiaomi-liuqin.dtb" "$OUT/sm8475-xiaomi-liuqin.raw.dtb"
cp "$WORK/touch/liuqin_bootloader_panel.ko" "$OUT/liuqin_bootloader_panel.ko"
cp "$WORK/obj/.config" "$OUT/kernel.config"
"${MAKE[@]}" -s --no-print-directory kernelrelease > "$OUT/kernel.release"

ls -lh "$OUT/Image" "$OUT/Image.gz" "$OUT/sm8475-xiaomi-liuqin.raw.dtb" "$OUT/liuqin_bootloader_panel.ko"
echo "Recovery kernel release: $(cat "$OUT/kernel.release")"
