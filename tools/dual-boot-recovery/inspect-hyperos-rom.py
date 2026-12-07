#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Inspect and extract key boot/recovery/SLPI inputs from a Xiaomi Fastboot .tgz ROM (e.g. OS3.0.7.0.VMYCNXM).

Host-only offline tool. Never touches any device.
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import tarfile
from pathlib import Path

KEY_IMAGES = (
    "boot.img",
    "recovery.img",
    "vendor_boot.img",
    "dtbo.img",
    "vbmeta.img",
    "vbmeta_system.img",
    "abl.elf",
    "xbl.elf",
    "tz.mbn",
    "hypvm.mbn",
    "NON-HLOS.bin",
    "BTFM.bin",
    "dspso.bin",
    "vm-bootsys.img",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_boot_or_rec(path: Path) -> dict:
    hdr = path.read_bytes()[:64]
    if len(hdr) < 64 or hdr[:8] != b"ANDROID!":
        return {"format": "unknown"}
    ver = struct.unpack_from("<I", hdr, 40)[0]
    info = {"format": "android-boot", "header_version": ver}
    avbtool = shutil.which("avbtool")
    if avbtool:
        res = subprocess.run([avbtool, "info_image", "--image", str(path)], capture_output=True, text=True)
        if res.returncode == 0:
            info["avb_info"] = res.stdout.strip()
    return info


def inspect_dtbo(path: Path) -> dict:
    raw = path.read_bytes()[:32]
    if len(raw) < 32 or struct.unpack_from(">I", raw, 0)[0] != 0xD7B7AB1E:
        return {"format": "unknown"}
    total_size, hdr_size, entry_size, entry_count = struct.unpack_from(">IIII", raw, 4)
    return {
        "format": "dtbo-table",
        "total_size": total_size,
        "header_size": hdr_size,
        "entry_size": entry_size,
        "entry_count": entry_count,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tgz", type=Path, required=True)
    p.add_argument("--expected-md5", help="Optional expected MD5 of the .tgz archive")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    img_dir = out / "images"
    img_dir.mkdir(exist_ok=True)

    tgz_md5 = md5_file(args.tgz)
    if args.expected_md5 and tgz_md5 != args.expected_md5.lower():
        raise SystemExit(f"MD5 mismatch: got {tgz_md5}, expected {args.expected_md5}")

    extracted = {}
    with tarfile.open(args.tgz, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = Path(member.name).name
            if name in KEY_IMAGES or name in ("flash_all.sh", "flash_all_except_storage.sh"):
                dst = img_dir / name
                with tf.extractfile(member) as src, dst.open("wb") as out_f:
                    shutil.copyfileobj(src, out_f, 1024 * 1024)
                meta = {"bytes": dst.stat().st_size, "sha256": sha256_file(dst)}
                if name in ("boot.img", "recovery.img", "vbmeta.img", "vbmeta_system.img"):
                    meta.update(inspect_boot_or_rec(dst))
                elif name == "dtbo.img":
                    meta.update(inspect_dtbo(dst))
                extracted[name] = meta

    report = {
        "archive": str(args.tgz),
        "archive_bytes": args.tgz.stat().st_size,
        "archive_md5": tgz_md5,
        "images": extracted,
    }
    (out / "rom-audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"archive_md5": tgz_md5, "extracted_count": len(extracted), "report": str(out / "rom-audit.json")}, indent=2))


if __name__ == "__main__":
    main()
