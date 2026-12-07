#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline host test suite for liuqin-recovery-daemon (with ASan/UBSan)."""
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BOOT_PART_BYTES = 2 * 1024 * 1024  # 2 MiB simulated boot_a for fast host testing


def make_boot_img(header_version: int, fill_byte: int, size: int = 128 * 1024) -> bytes:
    buf = bytearray([fill_byte] * size)
    buf[0:8] = b"ANDROID!"
    struct.pack_into("<I", buf, 40, header_version)
    return bytes(buf)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rpc(sock_path: Path, payload: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode())


def setup_fake_env(root: Path, battery: int = 80, bcb_cmd: bytes = b"boot-recovery\x00", extra_rec: bytes = b""):
    (root / "proc/sys/kernel/random").mkdir(parents=True, exist_ok=True)
    (root / "proc/sys/kernel/random/boot_id").write_text("11111111-2222-3333-4444-555555555555\n")
    (root / "proc/sys/kernel/osrelease").write_text("7.3.7-liuqin-recovery\n")
    (root / "proc/cmdline").write_text(
        "androidboot.serialno=TESTLIUQIN androidboot.slot_suffix=_a androidboot.verifiedbootstate=orange\n"
    )
    (root / "proc/uptime").write_text("42.5 10.0\n")
    (root / "proc/meminfo").write_text("MemTotal: 12000000 kB\nMemAvailable: 8000000 kB\n")
    (root / "etc").mkdir(parents=True, exist_ok=True)
    (root / "etc/liuqin-native-recovery.json").write_text(
        json.dumps({"build_id": "test-build-001", "fixed_installer_version": 1})
    )
    (root / "sys/class/power_supply/qcom-battmgr-bat").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/power_supply/qcom-battmgr-bat/capacity").write_text(f"{battery}\n")
    (root / "sys/class/backlight/ktz8866-backlight").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/backlight/ktz8866-backlight/max_brightness").write_text("4095\n")
    (root / "sys/class/backlight/ktz8866-backlight/brightness").write_text("2048\n")
    (root / "sys/class/block/sde10").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/block/sde10/uevent").write_text("PARTNAME=boot_a\n")
    (root / "sys/class/block/sde10/size").write_text(str(BOOT_PART_BYTES // 512) + "\n")
    (root / "sys/class/block/sde10/ro").write_text("1\n")

    store = root / "store"
    (store / "systems/fedora").mkdir(parents=True, exist_ok=True)
    (store / "systems/hyperos").mkdir(parents=True, exist_ok=True)
    (store / "systems/badhdr").mkdir(parents=True, exist_ok=True)

    fedora_img = make_boot_img(2, 0xA5)
    hyperos_img = make_boot_img(4, 0x5A)
    badhdr_img = make_boot_img(4, 0xEE)  # Claims linux but has header v4!

    (store / "systems/fedora/boot.img").write_bytes(fedora_img)
    (store / "systems/hyperos/boot.img").write_bytes(hyperos_img)
    (store / "systems/badhdr/boot.img").write_bytes(badhdr_img)

    registry = {
        "schema_version": 1,
        "default_id": "fedora",
        "systems": [
            {
                "id": "fedora",
                "name": "Fedora 45 (Linux 7.3.7)",
                "type": "linux",
                "partition": "linux_root",
                "filesystem": "ext4",
                "image": "systems/fedora/boot.img",
                "boot_sha256": sha256_bytes(fedora_img),
            },
            {
                "id": "hyperos",
                "name": "HyperOS 3 (OS3.0.7.0)",
                "type": "android",
                "partition": "userdata",
                "filesystem": "f2fs",
                "image": "systems/hyperos/boot.img",
                "boot_sha256": sha256_bytes(hyperos_img),
            },
            {
                "id": "badhdr",
                "name": "Broken Header Linux",
                "type": "linux",
                "partition": "linux_root",
                "filesystem": "ext4",
                "image": "systems/badhdr/boot.img",
                "boot_sha256": sha256_bytes(badhdr_img),
            },
        ],
    }
    (store / "registry.json").write_text(json.dumps(registry, indent=2) + "\n")

    # Initialize boot_a with zero-padded fedora_img
    boot_a = root / "boot_a.img"
    boot_a.write_bytes(fedora_img + b"\x00" * (BOOT_PART_BYTES - len(fedora_img)))

    # Initialize 64 KiB misc with BCB
    misc = root / "misc.img"
    misc_buf = bytearray(65536)
    misc_buf[0 : len(bcb_cmd)] = bcb_cmd
    if extra_rec:
        misc_buf[64 : 64 + len(extra_rec)] = extra_rec
    misc.write_bytes(bytes(misc_buf))

    return store, boot_a, misc, fedora_img, hyperos_img


def start_daemon(bin_path: Path, root: Path, sock: Path, store: Path, boot_a: Path, misc: Path, extra_args=()):
    cmd = [
        str(bin_path),
        "--test-mode",
        "--root", str(root),
        "--socket", str(sock),
        "--store-dir", str(store),
        "--boot-a", str(boot_a),
        "--misc", str(misc),
        *extra_args,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(50):
        if sock.exists():
            break
        time.sleep(0.05)
    assert sock.exists(), f"Daemon did not bind socket: {proc.stderr.read().decode()}"
    return proc


def stop_daemon(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    assert proc.returncode == 0, f"Daemon exited abnormally ({proc.returncode}): {proc.stderr.read().decode()}"


def main():
    bin_path = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="liuqin-rec-test-") as td:
        tmp = Path(td)

        # 1. Normal switch Fedora -> HyperOS + BCB cleanup + brightness + status
        env1 = tmp / "env1"
        store, boot_a, misc, fedora_img, hyperos_img = setup_fake_env(env1)
        sock = env1 / "ui.sock"
        proc = start_daemon(bin_path, env1, sock, store, boot_a, misc)
        try:
            st = rpc(sock, {"op": "status"})
            assert st["ok"] and st["result"]["device"] == "liuqin" and st["result"]["sealed"] is True
            assert st["result"]["battery"] == "80%"

            sys_res = rpc(sock, {"op": "systems"})
            assert sys_res["ok"] and sys_res["result"]["can_switch"] is True
            assert sys_res["result"]["systems"][0]["id"] == "fedora"
            assert sys_res["result"]["systems"][0]["is_default"] is True

            # Reject wrong header version (linux with v4 header)
            bad = rpc(sock, {"op": "prepare_switch", "system_id": "badhdr"})
            assert not bad["ok"] and "头部版本" in bad["error"]

            # Reject tampered boot.img
            orig_hyperos = (store / "systems/hyperos/boot.img").read_bytes()
            (store / "systems/hyperos/boot.img").write_bytes(orig_hyperos[:-1] + b"\xff")
            tampered = rpc(sock, {"op": "prepare_switch", "system_id": "hyperos"})
            assert not tampered["ok"] and "SHA-256" in tampered["error"]
            (store / "systems/hyperos/boot.img").write_bytes(orig_hyperos)

            # Prepare & execute valid switch to hyperos
            prep = rpc(sock, {"op": "prepare_switch", "system_id": "hyperos"})
            assert prep["ok"] and prep["result"]["target_name"] == "HyperOS 3 (OS3.0.7.0)"
            tok = prep["result"]["token"]

            # Wrong token must fail
            bad_tok = rpc(sock, {"op": "execute_switch", "token": "deadbeef"})
            assert not bad_tok["ok"]

            # Re-prepare & execute valid switch
            prep = rpc(sock, {"op": "prepare_switch", "system_id": "hyperos"})
            ex = rpc(sock, {"op": "execute_switch", "token": prep["result"]["token"]})
            assert ex["ok"] and ex["result"]["default_id"] == "hyperos"

            # Verify boot_a is exact zero-padded hyperos_img
            expected_boot_a = hyperos_img + b"\x00" * (BOOT_PART_BYTES - len(hyperos_img))
            assert boot_a.read_bytes() == expected_boot_a
            # Verify backup matches previous fedora_img
            expected_backup = fedora_img + b"\x00" * (BOOT_PART_BYTES - len(fedora_img))
            assert (store / "transactions/last-boot-a-backup.img").read_bytes() == expected_backup
            # Verify registry updated
            assert json.loads((store / "registry.json").read_text())["default_id"] == "hyperos"

            # Verify brightness adjustment
            br = rpc(sock, {"op": "brightness", "percent": 60})
            assert br["ok"] and br["result"]["brightness"] == 60

            # Verify BCB exit cleanup clears boot-recovery in misc
            pe = rpc(sock, {"op": "prepare_exit", "action": "system"})
            assert pe["ok"]
            ee = rpc(sock, {"op": "execute_exit", "token": pe["result"]["token"]})
            assert ee["ok"]
            assert misc.read_bytes()[:32] == b"\x00" * 32
        finally:
            stop_daemon(proc)

        # 2. Injected readback failure MUST automatically roll back boot_a & keep registry intact
        env2 = tmp / "env2"
        store2, boot_a2, misc2, fedora_img2, _ = setup_fake_env(env2)
        sock2 = env2 / "ui.sock"
        proc2 = start_daemon(bin_path, env2, sock2, store2, boot_a2, misc2, ("--inject-readback-fail",))
        try:
            prep2 = rpc(sock2, {"op": "prepare_switch", "system_id": "hyperos"})
            assert prep2["ok"]
            ex2 = rpc(sock2, {"op": "execute_switch", "token": prep2["result"]["token"]})
            assert not ex2["ok"] and "自动回滚" in ex2["error"]
            # boot_a2 must be byte-identical to pre-switch fedora_img2!
            assert boot_a2.read_bytes() == fedora_img2 + b"\x00" * (BOOT_PART_BYTES - len(fedora_img2))
            assert json.loads((store2 / "registry.json").read_text())["default_id"] == "fedora"
        finally:
            stop_daemon(proc2)

        # 3. Low battery (<30%) must refuse switch; pending-recovery args in BCB must be preserved!
        env3 = tmp / "env3"
        store3, boot_a3, misc3, _, _ = setup_fake_env(
            env3, battery=18, bcb_cmd=b"boot-recovery\x00", extra_rec=b"--wipe_data\n"
        )
        sock3 = env3 / "ui.sock"
        proc3 = start_daemon(bin_path, env3, sock3, store3, boot_a3, misc3)
        try:
            low = rpc(sock3, {"op": "prepare_switch", "system_id": "hyperos"})
            assert not low["ok"] and "电量低于" in low["error"]
            pe3 = rpc(sock3, {"op": "prepare_exit", "action": "system"})
            ee3 = rpc(sock3, {"op": "execute_exit", "token": pe3["result"]["token"]})
            assert ee3["ok"]
            # Must NOT wipe BCB with arguments (--wipe_data)!
            assert misc3.read_bytes().startswith(b"boot-recovery\x00")
        finally:
            stop_daemon(proc3)

    print("ALL RECOVERY DAEMON TESTS PASSED!")


if __name__ == "__main__":
    main()
