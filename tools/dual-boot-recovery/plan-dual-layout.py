#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Flexible partition layout planner for liuqin Route 3 dual boot (HyperOS + Fedora).

Pure offline arithmetic: reads a saved 4096-byte-sector factory GPT image
(--gpt-bin) or a synthetic capacity (--disk-gib 128|256|512), computes an
exact 4 MiB-aligned tail split:

    sda1..34 (factory preserved)
    -> sda35 userdata   (Android, shrunk in place, preserving GUIDs & attrs)
    -> sda36 linux_boot (LIUQIN_BOOT ext4, Recovery boot image store)
    -> sda37 linux_root (LIUQIN_ROOT ext4, Fedora rootfs)
    -> [optional] sda38 linux_home (LIUQIN_HOME ext4)

Never opens or writes any block device. Designed for both interactive user
review and future host/agent-driven installers.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

MIB = 1024 ** 2
GIB = 1024 ** 3
SECTOR_SIZE = 4096
ALIGNMENT = 4 * MIB
ALIGN_SECTORS = ALIGNMENT // SECTOR_SIZE

MIN_ANDROID_BYTES = 16 * GIB
MIN_BOOT_STORE_BYTES = 1 * GIB
MIN_ROOT_BYTES = 16 * GIB
MIN_HOME_BYTES = 8 * GIB

LINUX_TYPECODE = "8300"
USERDATA_NUM = 35
BOOT_STORE_NUM = 36
ROOT_NUM = 37
HOME_NUM = 38


@dataclass
class GptEntry:
    number: int
    start_lba: int
    end_lba: int
    name: str
    type_guid: str
    unique_guid: str
    attributes: int

    @property
    def sectors(self) -> int:
        return self.end_lba - self.start_lba + 1

    @property
    def bytes(self) -> int:
        return self.sectors * SECTOR_SIZE


@dataclass
class GptDisk:
    sector_size: int
    total_sectors: int
    first_usable_lba: int
    last_usable_lba: int
    disk_guid: str
    entries: list[GptEntry]


def load_gpt_bin(path: Path) -> GptDisk:
    raw = path.read_bytes()
    if len(raw) < SECTOR_SIZE * 4:
        raise ValueError(f"GPT image too small: {len(raw)} bytes")
    hdr = raw[SECTOR_SIZE : SECTOR_SIZE + 92]
    sig, _rev, _hsize, _crc, _rsv, _cur, bkp_lba, first_lba, last_lba = struct.unpack_from(
        "<8sIIIIQQQQ", hdr, 0
    )
    if sig != b"EFI PART":
        raise ValueError(f"Invalid GPT signature in {path}: {sig!r}")
    disk_guid = str(uuid.UUID(bytes_le=hdr[56:72]))
    part_lba, num_parts, part_sz, _part_crc = struct.unpack_from("<QIII", hdr, 72)
    if part_lba != 2 or part_sz != 128:
        raise ValueError(f"Unexpected GPT table layout: part_lba={part_lba}, part_sz={part_sz}")

    entries: list[GptEntry] = []
    for i in range(num_parts):
        off = int(part_lba) * SECTOR_SIZE + i * part_sz
        ent = raw[off : off + part_sz]
        s, e, attr = struct.unpack_from("<QQQ", ent, 32)
        if s == 0 and e == 0:
            continue
        tguid = str(uuid.UUID(bytes_le=ent[0:16]))
        uguid = str(uuid.UUID(bytes_le=ent[16:32]))
        name = ent[56:128].decode("utf-16le").rstrip("\x00")
        entries.append(
            GptEntry(
                number=i + 1,
                start_lba=s,
                end_lba=e,
                name=name,
                type_guid=tguid,
                unique_guid=uguid,
                attributes=attr,
            )
        )
    return GptDisk(
        sector_size=SECTOR_SIZE,
        total_sectors=bkp_lba + 1,
        first_usable_lba=first_lba,
        last_usable_lba=last_lba,
        disk_guid=disk_guid,
        entries=entries,
    )


def synthetic_disk(gib: int) -> GptDisk:
    # Stock sda1..34 end at LBA 2,758,143; userdata starts at 2,758,144 on all liuqin SKUs.
    # Realistic UFS usable GiB for 128/256/512 GB SKUs (approximate for preview only).
    approx_sectors = {
        128: 30_900_000,
        256: 61_731_840,
        512: 124_212_224,
    }.get(gib, int(gib * GIB // SECTOR_SIZE))
    last_usable = approx_sectors - 6
    ud = GptEntry(
        number=35,
        start_lba=2_758_144,
        end_lba=last_usable,
        name="userdata",
        type_guid="1b81e7e6-f50d-419b-a739-2aamma000000".replace("aamma", "2a000")[:36],
        unique_guid="00000000-0000-0000-0000-000000000035",
        attributes=0,
    )
    ud.type_guid = "1b81e7e6-f50d-419b-a739-2a0000000000"
    rescue = GptEntry(
        number=34,
        start_lba=2_725_376,
        end_lba=2_758_143,
        name="rescue",
        type_guid="00000000-0000-0000-0000-000000000034",
        unique_guid="00000000-0000-0000-0000-000000000034",
        attributes=0,
    )
    return GptDisk(
        sector_size=SECTOR_SIZE,
        total_sectors=approx_sectors,
        first_usable_lba=6,
        last_usable_lba=last_usable,
        disk_guid="00000000-0000-0000-0000-000000000000",
        entries=[rescue, ud],
    )


def parse_size(spec: str, pool_bytes: int) -> int:
    s = spec.strip().upper()
    if s in ("0", "0G", "0M", "NONE"):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%", s)
    if m:
        pct = float(m.group(1))
        if pct < 0 or pct > 100:
            raise ValueError(f"Percentage out of range: {spec}")
        return int(pool_bytes * pct / 100.0)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([GM])I?B?", s)
    if m:
        val = float(m.group(1))
        unit = GIB if m.group(2) == "G" else MIB
        return int(val * unit)
    raise ValueError(f"Invalid size spec '{spec}' (use e.g. 160G, 2048M, or 50%)")


def align_up(lba: int) -> int:
    rem = lba % ALIGN_SECTORS
    return lba if rem == 0 else lba + (ALIGN_SECTORS - rem)


def align_down(lba: int) -> int:
    return lba - (lba % ALIGN_SECTORS)


def plan_layout(
    disk: GptDisk,
    android_spec: str,
    boot_store_spec: str,
    home_spec: str,
    device: str = "/dev/sda",
) -> dict:
    by_num = {e.number: e for e in disk.entries}
    if USERDATA_NUM not in by_num or by_num[USERDATA_NUM].name != "userdata":
        raise ValueError("Factory GPT must have partition 35 named 'userdata'")
    ud = by_num[USERDATA_NUM]
    if any(e.number > USERDATA_NUM for e in disk.entries):
        raise ValueError("Input GPT already contains partitions beyond #35 (expected factory base)")

    tail_start = ud.start_lba
    tail_end = disk.last_usable_lba
    tail_bytes = (tail_end - tail_start + 1) * SECTOR_SIZE

    android_req = parse_size(android_spec, tail_bytes)
    boot_req = parse_size(boot_store_spec, tail_bytes)
    home_req = parse_size(home_spec, tail_bytes)

    if android_req < MIN_ANDROID_BYTES:
        raise ValueError(
            f"Android userdata ({android_req / GIB:.2f} GiB) below minimum {MIN_ANDROID_BYTES // GIB} GiB"
        )
    if boot_req < MIN_BOOT_STORE_BYTES:
        raise ValueError(
            f"linux_boot ({boot_req / GIB:.2f} GiB) below minimum {MIN_BOOT_STORE_BYTES // GIB} GiB"
        )

    # Place userdata starting at its exact factory start_lba, ending 1 sector before 4 MiB boundary
    boot_start = align_up(tail_start + (android_req // SECTOR_SIZE))
    ud_end = boot_start - 1
    ud_bytes = (ud_end - tail_start + 1) * SECTOR_SIZE
    if ud_bytes < MIN_ANDROID_BYTES:
        raise ValueError("Computed userdata size below minimum after alignment")

    root_start = align_up(boot_start + (boot_req // SECTOR_SIZE))
    boot_end = root_start - 1
    boot_bytes = (boot_end - boot_start + 1) * SECTOR_SIZE

    partitions = [
        {
            "number": USERDATA_NUM,
            "name": "userdata",
            "fs_label": None,
            "fs_type": "f2fs (HyperOS first-boot)",
            "start_lba": tail_start,
            "end_lba": ud_end,
            "bytes": ud_bytes,
            "gib": round(ud_bytes / GIB, 2),
            "type_guid": ud.type_guid,
            "unique_guid": ud.unique_guid,
            "attributes": f"0x{ud.attributes:016x}",
            "action": "shrink_in_place_and_wipe_head_16m",
        },
        {
            "number": BOOT_STORE_NUM,
            "name": "linux_boot",
            "fs_label": "LIUQIN_BOOT",
            "fs_type": "ext4",
            "start_lba": boot_start,
            "end_lba": boot_end,
            "bytes": boot_bytes,
            "gib": round(boot_bytes / GIB, 2),
            "type_code": LINUX_TYPECODE,
            "action": "create_and_format",
        },
    ]

    if home_req > 0:
        if home_req < MIN_HOME_BYTES:
            raise ValueError(f"linux_home below minimum {MIN_HOME_BYTES // GIB} GiB")
        home_start = align_down(tail_end + 1 - (home_req // SECTOR_SIZE))
        root_end = home_start - 1
        root_bytes = (root_end - root_start + 1) * SECTOR_SIZE
        home_bytes = (tail_end - home_start + 1) * SECTOR_SIZE
        if root_bytes < MIN_ROOT_BYTES:
            raise ValueError(
                f"Remaining linux_root ({root_bytes / GIB:.2f} GiB) below minimum {MIN_ROOT_BYTES // GIB} GiB"
            )
        partitions.append(
            {
                "number": ROOT_NUM,
                "name": "linux_root",
                "fs_label": "LIUQIN_ROOT",
                "fs_type": "ext4",
                "start_lba": root_start,
                "end_lba": root_end,
                "bytes": root_bytes,
                "gib": round(root_bytes / GIB, 2),
                "type_code": LINUX_TYPECODE,
                "action": "create_and_format",
            }
        )
        partitions.append(
            {
                "number": HOME_NUM,
                "name": "linux_home",
                "fs_label": "LIUQIN_HOME",
                "fs_type": "ext4",
                "start_lba": home_start,
                "end_lba": tail_end,
                "bytes": home_bytes,
                "gib": round(home_bytes / GIB, 2),
                "type_code": LINUX_TYPECODE,
                "action": "create_and_format",
            }
        )
    else:
        root_end = tail_end
        root_bytes = (root_end - root_start + 1) * SECTOR_SIZE
        if root_bytes < MIN_ROOT_BYTES:
            raise ValueError(
                f"Remaining linux_root ({root_bytes / GIB:.2f} GiB) below minimum {MIN_ROOT_BYTES // GIB} GiB"
            )
        partitions.append(
            {
                "number": ROOT_NUM,
                "name": "linux_root",
                "fs_label": "LIUQIN_ROOT",
                "fs_type": "ext4",
                "start_lba": root_start,
                "end_lba": root_end,
                "bytes": root_bytes,
                "gib": round(root_bytes / GIB, 2),
                "type_code": LINUX_TYPECODE,
                "action": "create_and_format",
            }
        )

    # Render exact sgdisk arguments (preserves userdata Type/Unique GUID & attrs)
    sgdisk_args = [
        "sgdisk",
        f"--delete={USERDATA_NUM}",
        f"--new={USERDATA_NUM}:{tail_start}:{ud_end}",
        f"--typecode={USERDATA_NUM}:{ud.type_guid}",
        f"--partition-guid={USERDATA_NUM}:{ud.unique_guid}",
        f"--change-name={USERDATA_NUM}:userdata",
    ]
    if ud.attributes:
        sgdisk_args.append(f"--attributes={USERDATA_NUM}:=:{ud.attributes:016x}")
    for p in partitions[1:]:
        sgdisk_args += [
            f"--new={p['number']}:{p['start_lba']}:{p['end_lba']}",
            f"--typecode={p['number']}:{LINUX_TYPECODE}",
            f"--change-name={p['number']}:{p['name']}",
        ]
    sgdisk_args.append(device)

    return {
        "schema_version": 1,
        "sector_size": SECTOR_SIZE,
        "alignment_mib": ALIGNMENT // MIB,
        "disk_guid": disk.disk_guid,
        "total_gib": round(disk.total_sectors * SECTOR_SIZE / GIB, 2),
        "preserved_factory_partitions": "1..34",
        "tail_pool_gib": round(tail_bytes / GIB, 2),
        "inputs": {
            "android_size": android_spec,
            "boot_store_size": boot_store_spec,
            "home_size": home_spec,
        },
        "tail_partitions": partitions,
        "sgdisk_cmd": sgdisk_args,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--gpt-bin", type=Path, help="Saved factory sda-head GPT binary (4096 B sectors)")
    src.add_argument("--disk-gib", type=int, help="Synthetic SKU capacity for offline preview (128, 256, 512)")
    ap.add_argument("--android-size", default="50%", help="HyperOS userdata size (e.g. 50%%, 200G; default 50%%)")
    ap.add_argument("--boot-store-size", default="2G", help="linux_boot store size (e.g. 1G, 2G; default 2G)")
    ap.add_argument("--home-size", default="0", help="Optional linux_home size (default 0 = single linux_root)")
    ap.add_argument("--device", default="/dev/sda", help="Target device node in rendered sgdisk command")
    ap.add_argument("--json", action="store_true", help="Emit JSON plan only")
    ap.add_argument("--out", type=Path, help="Optional file path to save JSON plan")
    args = ap.parse_args()

    disk = load_gpt_bin(args.gpt_bin) if args.gpt_bin else synthetic_disk(args.disk_gib)
    plan = plan_layout(disk, args.android_size, args.boot_store_size, args.home_size, args.device)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(plan, indent=2))
        return 0

    print(f"Disk GUID : {plan['disk_guid']} ({plan['total_gib']} GiB, sector={plan['sector_size']} B)")
    print(f"Preserved : sda{plan['preserved_factory_partitions']} (factory geometry, GUIDs & attributes untouched)")
    print(f"Tail pool : {plan['tail_pool_gib']} GiB (4 MiB aligned)\n")
    print(f"{'Part':<6} {'Name':<12} {'Label':<12} {'Start LBA':>11} {'End LBA':>11} {'Size':>10}  FS / Role")
    print("-" * 82)
    for p in plan["tail_partitions"]:
        lbl = p["fs_label"] or "-"
        print(
            f"sda{p['number']:<3} {p['name']:<12} {lbl:<12} {p['start_lba']:>11d} {p['end_lba']:>11d} "
            f"{p['gib']:>7.2f} GiB  {p['fs_type']}"
        )
    print("\nDry-run sgdisk command:")
    print("  " + " \\\n    ".join(plan["sgdisk_cmd"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
