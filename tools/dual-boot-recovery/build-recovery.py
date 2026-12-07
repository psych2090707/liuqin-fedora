#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Assemble liuqin Route 3 Native Touch Recovery (RAM test image + optional fixed recovery_a image).

Host-only offline builder. Never accesses a connected device or modifies partitions.
"""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
RECOVERY_PARTITION_BYTES = 104_857_600  # 100 MiB (liuqin recovery_a)
BOOT_CMDLINE = "console=tty0 loglevel=4 firmware_class.path=/lib/firmware pd_ignore_unused clk_ignore_unused"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, **kwargs):
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


def build_recovery_dtb(raw_dtb: Path, stock_analysis_dir: Path, out_dtb: Path, work: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    dtc = shutil.which("dtc")
    fdtoverlay = shutil.which("fdtoverlay")
    fdtget = shutil.which("fdtget")
    fdtput = shutil.which("fdtput")
    for name, path in (("dtc", dtc), ("fdtoverlay", fdtoverlay), ("fdtget", fdtget), ("fdtput", fdtput)):
        if not path:
            raise RuntimeError(f"Missing required host tool: {name}")

    def apply_dts(dts_path: Path, base: Path, target: Path):
        dtbo = target.with_suffix(".dtbo")
        run([dtc, "-q", "-@", "-I", "dts", "-O", "dtb", "-o", dtbo, dts_path])
        run([fdtoverlay, "-i", base, "-o", target, dtbo])

    # 1. Inject /chosen/bootargs
    cmd_dts = work / "bootargs.dts"
    cmd_dts.write_text(
        '/dts-v1/;\n/plugin/;\n/ { fragment@0 { target-path = "/chosen"; '
        f'__overlay__ {{ bootargs = {json.dumps(BOOT_CMDLINE)}; }}; }}; }};\n',
        encoding="utf-8",
    )
    apply_dts(cmd_dts, raw_dtb, work / "step1-bootargs.dtb")

    # 2. Inject ABL board selection metadata (msm-id, board-id, xiaomi,miboard-id)
    abl_overlay = PROJECT / "upstream/xiaomipad-6pro-mainline/device/liuqin-abl-boot-overlay.dts"
    apply_dts(abl_overlay, work / "step1-bootargs.dtb", work / "step2-abl.dtb")

    # 3. Inject 1781 ABL overlay symbols + /liuqin-abl-overlay-sink
    # Patch a scratch copy of upstream abl-symbols.py with overlays/boot/abl-symbols-dtc-labels.patch
    # so newer dtc's restored labels are parsed cleanly (upstream/ remains untouched).
    dtbo_dir = stock_analysis_dir / "dtbo"
    dtbs_dir = stock_analysis_dir / "vendor_boot/dtbs"
    if not dtbo_dir.is_dir() or not dtbs_dir.is_dir():
        raise RuntimeError(f"Expected dtbo/ and vendor_boot/dtbs/ inside {stock_analysis_dir}")
    compat_root = work / "upstream-compat"
    (compat_root / "tools/lib").mkdir(parents=True, exist_ok=True)
    shutil.copy2(PROJECT / "upstream/xiaomipad-6pro-mainline/tools/lib/abl-symbols.py",
                 compat_root / "tools/lib/abl-symbols.py")
    compat_patch = PROJECT / "overlays/boot/abl-symbols-dtc-labels.patch"
    if compat_patch.is_file():
        run(["patch", "--batch", "--fuzz=0", "-p1", "-d", compat_root],
            stdin=compat_patch.open("rb"))
    abl_symbols = compat_root / "tools/lib/abl-symbols.py"
    sym_cmd = [
        sys.executable, abl_symbols,
        "--boot-dtb", work / "step2-abl.dtb",
        "--overlay-dir", dtbo_dir,
        "--output", work / "step3-symbols.dtb",
        "--dtc", dtc,
        "--sink-phandle",
    ]
    base_dtbs = sorted(dtbs_dir.glob("*.dtb"))
    if not base_dtbs:
        raise RuntimeError(f"No stock base DTBs found in {dtbs_dir}")
    for b in base_dtbs:
        sym_cmd += ["--symbols-from-dtb", b]
    run(sym_cmd)

    # 4. Disable MDSS/GPU/DISPCC so bootloader simplefb remains untouched
    disp_overlay = PROJECT / "tools/dual-boot-recovery/kernel/native-display-overlay.dts"
    disp_dtb = work / "step4-disp.dtb"
    apply_dts(disp_overlay, work / "step3-symbols.dtb", disp_dtb)

    # 4b. Restore reserved-memory/splash_region@b8000000 so ABL keeps the panel ON for simplefb!
    # (Desktop Linux renames it to linux_splash@b8000000 so ABL disables display before DRM.)
    dts_text = subprocess.check_output([dtc, "-q", "-@", "-I", "dtb", "-O", "dts", str(disp_dtb)], text=True)
    if "linux_splash@b8000000" in dts_text:
        dts_text = dts_text.replace("linux_splash@b8000000", "splash_region@b8000000")
    if "splash_region@b8000000" not in dts_text:
        raise RuntimeError("Recovery DTB missing splash_region@b8000000 (ABL would turn off display!)")
    splash_dts = work / "step4b-splash.dts"
    splash_dts.write_text(dts_text, encoding="utf-8")
    run([dtc, "-q", "-@", "-I", "dts", "-O", "dtb", "-o", out_dtb, splash_dts])

    # 5. Apply Recovery maintenance DTB markers & disable audio/stylus
    def fdt_children(node: str):
        res = subprocess.run([fdtget, "-l", str(out_dtb), node], capture_output=True, text=True)
        return res.stdout.splitlines() if res.returncode == 0 else []

    def fdt_disable(node: str):
        run([fdtput, "-t", "s", out_dtb, node, "status", "disabled"])
        for child in fdt_children(node):
            fdt_disable(node.rstrip("/") + "/" + child)

    def fdt_remove_prop(node: str, prop: str):
        res = subprocess.run([fdtget, "-p", str(out_dtb), node], capture_output=True, text=True)
        if res.returncode == 0 and prop in res.stdout.splitlines():
            run([fdtput, "-d", out_dtb, node, prop])

    run([fdtput, out_dtb, "/", "liuqin,recovery"])
    if subprocess.run([fdtget, "-p", str(out_dtb), "/pmic-glink"], capture_output=True).returncode == 0:
        run([fdtput, out_dtb, "/pmic-glink", "liuqin,recovery"])

    # Disable audio & GPR while keeping ADSP alive for PMIC battery telemetry
    disabled = ["/sound", "/audio-codec", "/soc@0/remoteproc@3000000/glink-edge/gpr"]
    for child in fdt_children("/soc@0"):
        if child.startswith(("codec@", "soundwire@")):
            disabled.append("/soc@0/" + child)
    for node in disabled:
        if subprocess.run([fdtget, "-p", str(out_dtb), node], capture_output=True).returncode == 0:
            fdt_disable(node)

    # Keep USB peripheral-only in Recovery
    usb = "/soc@0/usb@a600000"
    if subprocess.run([fdtget, "-p", str(out_dtb), usb], capture_output=True).returncode == 0:
        run([fdtput, "-t", "s", out_dtb, usb, "dr_mode", "peripheral"])
        run([fdtput, out_dtb, usb, "liuqin,recovery"])
    phy = "/soc@0/phy@88e8000"
    if subprocess.run([fdtget, "-p", str(out_dtb), phy], capture_output=True).returncode == 0:
        run([fdtput, out_dtb, phy, "liuqin,recovery"])

    # Remove stylus flag on NVT touchscreen so LVGL receives clean finger touch only
    touch = "/soc@0/geniqup@9c0000/spi@990000/touchscreen@0"
    fdt_remove_prop(touch, "novatek,pen-support")


def build_ramdisk(staging: Path, out_cpio_gz: Path, kernel_release: str, fixed_role: bool,
                  busybox: Path, ui_bin: Path, power_bin: Path, daemon_bin: Path, touch_ko: Path,
                  touch_fw_dir: Path, adsp_fw_dir: Path | None) -> dict:
    for d in ("bin", "sbin", "usr/bin", "usr/sbin", "usr/lib/liuqin", "etc", "proc", "sys", "dev", "run", "tmp", "mnt",
              "lib/firmware/novatek/liuqin", "lib/firmware/qcom/sm8475/liuqin"):
        (staging / d).mkdir(parents=True, exist_ok=True)

    init_src = PROJECT / "tools/dual-boot-recovery/initramfs/init"
    shutil.copy2(init_src, staging / "init")
    os.chmod(staging / "init", 0o755)

    shutil.copy2(busybox, staging / "bin/busybox")
    os.chmod(staging / "bin/busybox", 0o755)
    for applet in ("sh", "ash", "mount", "umount", "insmod", "dmesg", "tail", "sleep", "usleep", "mkdir", "cat", "uname", "ls", "cp", "mv", "rm"):
        link = staging / "bin" / applet
        if not link.exists():
            os.symlink("busybox", link)

    shutil.copy2(ui_bin, staging / "usr/bin/liuqin-recovery-ui")
    os.chmod(staging / "usr/bin/liuqin-recovery-ui", 0o755)

    shutil.copy2(power_bin, staging / "usr/sbin/liuqin-ui-power")
    os.chmod(staging / "usr/sbin/liuqin-ui-power", 0o755)

    shutil.copy2(daemon_bin, staging / "usr/sbin/liuqin-recovery-daemon")
    os.chmod(staging / "usr/sbin/liuqin-recovery-daemon", 0o755)

    shutil.copy2(touch_ko, staging / "usr/lib/liuqin/liuqin_bootloader_panel.ko")
    os.chmod(staging / "usr/lib/liuqin/liuqin_bootloader_panel.ko", 0o644)

    # Touch firmware (both CSOT and Tianma)
    for name in ("novatek_nt36532_m81_fw_csot.bin", "novatek_nt36532_m81_fw_tm.bin"):
        src = touch_fw_dir / name
        if not src.is_file():
            raise RuntimeError(f"Missing touch firmware: {src}")
        shutil.copy2(src, staging / "lib/firmware/novatek/liuqin" / name)

    # Optional ADSP firmware for battery telemetry inside Recovery
    adsp_count = 0
    if adsp_fw_dir and adsp_fw_dir.is_dir():
        for f in sorted(adsp_fw_dir.glob("adsp.*")):
            if f.is_file():
                shutil.copy2(f, staging / "lib/firmware/qcom/sm8475/liuqin" / f.name)
                adsp_count += 1

    payload_hashes = {
        "init": sha256_file(staging / "init"),
        "bin/busybox": sha256_file(staging / "bin/busybox"),
        "usr/bin/liuqin-recovery-ui": sha256_file(staging / "usr/bin/liuqin-recovery-ui"),
        "usr/sbin/liuqin-ui-power": sha256_file(staging / "usr/sbin/liuqin-ui-power"),
        "usr/sbin/liuqin-recovery-daemon": sha256_file(staging / "usr/sbin/liuqin-recovery-daemon"),
        "usr/lib/liuqin/liuqin_bootloader_panel.ko": sha256_file(staging / "usr/lib/liuqin/liuqin_bootloader_panel.ko"),
    }
    build_id = hashlib.sha256(json.dumps(payload_hashes, sort_keys=True).encode()).hexdigest()[:24]
    manifest = {
        "schema_version": 1,
        "device": "liuqin",
        "kernel_release": kernel_release,
        "display_profile": "bootloader-simplefb",
        "ui_version": 1,
        "touch_version": 1,
        "tablet_boot_switch_version": 1,
        "bcb_cleanup_version": 1,
        "fixed_installer_version": 1 if fixed_role else 0,
        "adsp_firmware_files": adsp_count,
        "build_id": build_id,
        "payload_sha256": payload_hashes,
    }
    (staging / "etc/liuqin-native-recovery.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Pack deterministic newc cpio archive and gzip -9 -n
    file_list = []
    for root, dirs, files in os.walk(staging):
        dirs.sort()
        files.sort()
        rel_root = Path(root).relative_to(staging)
        if str(rel_root) != ".":
            file_list.append(rel_root.as_posix())
        for name in files:
            file_list.append((rel_root / name).as_posix())

    cpio_raw = out_cpio_gz.with_suffix("")
    proc = subprocess.run(
        ["cpio", "-o", "-H", "newc", "--reproducible", "-R", "0:0"],
        input=("\n".join(file_list) + "\n").encode(),
        cwd=staging,
        capture_output=True,
        check=True,
    )
    out_cpio_gz.write_bytes(gzip.compress(proc.stdout, compresslevel=9, mtime=0))
    return manifest


def ensure_rsa2048_key(key_path: Path) -> None:
    if key_path.is_file():
        return
    key_path.parent.mkdir(parents=True, exist_ok=True)
    run(["openssl", "genrsa", "-out", key_path, "2048"])
    os.chmod(key_path, 0o600)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel-dir", type=Path, default=PROJECT / "out/dual-boot/build/kernel-7.3.7")
    p.add_argument("--ui-dir", type=Path, default=PROJECT / "out/dual-boot/build/ui-aarch64")
    p.add_argument("--daemon-dir", type=Path, default=PROJECT / "out/dual-boot/build/daemon-aarch64")
    p.add_argument("--busybox", type=Path, default=PROJECT / "out/boot/toolchain/busybox-1.36.1-aarch64-static")
    p.add_argument("--stock-rom-dir", type=Path, default=PROJECT / "inputs/stock-rom/extracted-boot/analysis")
    p.add_argument("--touch-fw-dir", type=Path, default=PROJECT / "inputs/firmware/liuqin/touch-nt36532/vendor/firmware")
    p.add_argument("--adsp-fw-dir", type=Path, default=PROJECT / "inputs/firmware/liuqin/dsp-sm8475/vendor/qcom/sm8475/liuqin")
    p.add_argument("--dtbo", type=Path, help="Stock dtbo.img to embed for fixed recovery_a build (optional)")
    p.add_argument("--avb-key", type=Path, default=PROJECT / "out/dual-boot/keys/recovery-rsa2048.pem")
    p.add_argument("--rollback-index", type=int, default=1)
    p.add_argument("--out", type=Path, default=PROJECT / "out/dual-boot/recovery-images")
    args = p.parse_args()

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    mkbootimg = PROJECT / "cache/upstream-v0.6.0/mkbootimg/mkbootimg.py"
    unpack_bootimg = PROJECT / "cache/upstream-v0.6.0/mkbootimg/unpack_bootimg.py"
    if not mkbootimg.is_file():
        mkbootimg = Path(shutil.which("mkbootimg") or "")
    if not mkbootimg.is_file():
        raise RuntimeError("mkbootimg not found")

    kernel_gz = args.kernel_dir / "Image.gz"
    raw_dtb = args.kernel_dir / "sm8475-xiaomi-liuqin.raw.dtb"
    touch_ko = args.kernel_dir / "liuqin_bootloader_panel.ko"
    kernel_release = (args.kernel_dir / "kernel.release").read_text().strip()

    with tempfile.TemporaryDirectory(prefix="liuqin-rec-build-") as td:
        work = Path(td)
        rec_dtb = out / "recovery.dtb"
        build_recovery_dtb(raw_dtb, args.stock_rom_dir, rec_dtb, work / "dtb")

        # 1. RAM-testable recovery-ram.img
        ram_cpio_gz = out / "recovery-ram-ramdisk.cpio.gz"
        ram_manifest = build_ramdisk(
            work / "ram-root", ram_cpio_gz, kernel_release, False,
            args.busybox, args.ui_dir / "liuqin-recovery-ui", args.ui_dir / "liuqin-ui-power",
            args.daemon_dir / "liuqin-recovery-daemon", touch_ko, args.touch_fw_dir, args.adsp_fw_dir,
        )
        ram_img = out / "recovery-ram.img"
        run([
            sys.executable, mkbootimg,
            "--header_version", "2",
            "--pagesize", "4096",
            "--base", "0",
            "--kernel_offset", "0x00008000",
            "--ramdisk_offset", "0x01000000",
            "--tags_offset", "0x00000100",
            "--dtb_offset", "0x01f00000",
            "--kernel", kernel_gz,
            "--ramdisk", ram_cpio_gz,
            "--dtb", rec_dtb,
            "--cmdline", "",
            "--output", ram_img,
        ])
        if unpack_bootimg.is_file():
            run([sys.executable, unpack_bootimg, "--boot_img", ram_img, "--out", work / "unpack-ram", "--format", "info"],
                stdout=subprocess.DEVNULL)

        summary = {
            "kernel_release": kernel_release,
            "recovery_dtb_sha256": sha256_file(rec_dtb),
            "ram_image": {
                "path": str(ram_img),
                "bytes": ram_img.stat().st_size,
                "sha256": sha256_file(ram_img),
                "build_id": ram_manifest["build_id"],
            },
        }

        # 2. Optional Fixed recovery-fixed.img (Header v2 + embedded DTBO + AVB RSA2048 Hash Footer)
        if args.dtbo:
            avbtool = shutil.which("avbtool")
            if not avbtool:
                raise RuntimeError("avbtool not found on PATH")
            ensure_rsa2048_key(args.avb_key)

            # Trim DTBO table to exact header total_size
            dtbo_raw = args.dtbo.read_bytes()
            if len(dtbo_raw) < 32 or struct.unpack_from(">I", dtbo_raw, 0)[0] != 0xD7B7AB1E:
                raise RuntimeError(f"Invalid DTBO magic in {args.dtbo}")
            dtbo_size = struct.unpack_from(">I", dtbo_raw, 4)[0]
            dtbo_trimmed = work / "embedded.dtbo"
            dtbo_trimmed.write_bytes(dtbo_raw[:dtbo_size])

            fixed_cpio_gz = out / "recovery-fixed-ramdisk.cpio.gz"
            fixed_manifest = build_ramdisk(
                work / "fixed-root", fixed_cpio_gz, kernel_release, True,
                args.busybox, args.ui_dir / "liuqin-recovery-ui", args.ui_dir / "liuqin-ui-power",
                args.daemon_dir / "liuqin-recovery-daemon", touch_ko, args.touch_fw_dir, args.adsp_fw_dir,
            )
            fixed_stage = work / "recovery.img"
            run([
                sys.executable, mkbootimg,
                "--header_version", "2",
                "--pagesize", "4096",
                "--base", "0",
                "--kernel_offset", "0x00008000",
                "--ramdisk_offset", "0x01000000",
                "--tags_offset", "0x00000100",
                "--dtb_offset", "0x01f00000",
                "--kernel", kernel_gz,
                "--ramdisk", fixed_cpio_gz,
                "--dtb", rec_dtb,
                "--recovery_dtbo", dtbo_trimmed,
                "--cmdline", "",
                "--output", fixed_stage,
            ])
            payload_bytes = fixed_stage.stat().st_size
            if payload_bytes > RECOVERY_PARTITION_BYTES - 128 * 1024:
                raise RuntimeError(f"Fixed recovery payload ({payload_bytes} B) exceeds 100 MiB partition budget")

            salt = sha256_file(fixed_stage)
            run([
                avbtool, "add_hash_footer",
                "--image", fixed_stage,
                "--partition_name", "recovery",
                "--partition_size", str(RECOVERY_PARTITION_BYTES),
                "--algorithm", "SHA256_RSA2048",
                "--key", args.avb_key,
                "--salt", salt,
                "--rollback_index", str(args.rollback_index),
            ])
            avb_verify = run([avbtool, "verify_image", "--image", fixed_stage, "--key", args.avb_key],
                             capture_output=True, text=True)
            (out / "avb-verify.txt").write_text(avb_verify.stdout, encoding="utf-8")
            fixed_img = out / "recovery-fixed.img"
            shutil.copy2(fixed_stage, fixed_img)

            summary["fixed_image"] = {
                "path": str(fixed_img),
                "payload_bytes": payload_bytes,
                "partition_bytes": fixed_img.stat().st_size,
                "sha256": sha256_file(fixed_img),
                "embedded_dtbo_bytes": dtbo_size,
                "embedded_dtbo_sha256": sha256_file(dtbo_trimmed),
                "build_id": fixed_manifest["build_id"],
                "avb_verified": True,
            }

        (out / "build-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
