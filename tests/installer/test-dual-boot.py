#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline tests for Route 3 dual-boot layout, boot store, recovery packaging, and dry-run."""
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / 'installer/lib'))
import liuqin_layout as layout


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_synthetic_boot(version: int, page: int = 4096) -> bytes:
    hdr = bytearray(page)
    hdr[0:8] = b'ANDROID!'
    struct.pack_into('<I', hdr, 8, 4096)  # kernel_size
    struct.pack_into('<I', hdr, 40, version)
    if version == 2:
        struct.pack_into('<I', hdr, 16, 4096)  # ramdisk_size
        struct.pack_into('<I', hdr, 36, page)
        struct.pack_into('<I', hdr, 1644, 1660)
        struct.pack_into('<I', hdr, 1648, 4096)  # dtb_size
        return bytes(hdr) + b'\xaa' * 4096 + b'\xbb' * 4096 + b'\xcc' * 4096
    elif version == 4:
        struct.pack_into('<I', hdr, 20, 1584)
        return bytes(hdr) + b'\xdd' * 4096
    raise ValueError(version)


def make_synthetic_dtbo() -> bytes:
    # Minimal valid DTBO table header (magic 0xd7b7ab1e, total_size=64, header_size=32, entry_count=0)
    hdr = struct.pack('>8I', 0xD7B7AB1E, 64, 32, 32, 0, 32, 0, 0)
    return hdr + b'\x00' * 32


def test_layout_engine():
    disk = layout.reference_stock_disk()
    region = disk.usable_end - disk.by_name(layout.USERDATA_NAME).start
    a, r, b = layout.resolve_sizes('dual-boot', None, None, region, boot_store='default')
    plan = layout.plan_layout(disk, 'dual-boot', a, r, boot_store=b)
    names = [e.name for e in plan.entries]
    assert names == ['userdata', 'linux_boot', 'linux_root'], names
    assert [e.number for e in plan.entries] == [35, 36, 37]
    assert plan.entry('linux_boot').size == 2 * layout.GIB
    assert plan.entry('linux_root').end == disk.usable_end
    for e in plan.entries[1:]:
        assert e.start % layout.ALIGNMENT == 0, f'unaligned {e.name}'

    # With explicit --root-size -> creates linux_home as #38
    a2, r2, b2 = layout.resolve_sizes('dual-boot', '40%', '32G', region, boot_store='2G')
    plan2 = layout.plan_layout(disk, 'dual-boot', a2, r2, boot_store=b2)
    assert [e.name for e in plan2.entries] == ['userdata', 'linux_boot', 'linux_root', 'linux_home']
    assert [e.number for e in plan2.entries] == [35, 36, 37, 38]

    # Refusals
    for bad_args in (
        ('0', None, '2G'),
        ('50%', None, '512M'),
        ('99%', None, '2G'),
    ):
        try:
            ba, br, bb = layout.resolve_sizes('dual-boot', bad_args[0], bad_args[1], region, boot_store=bad_args[2])
            layout.plan_layout(disk, 'dual-boot', ba, br, boot_store=bb)
            raise AssertionError(f'expected LayoutError for {bad_args}')
        except layout.LayoutError:
            pass
    print('PASS: dual-boot layout engine (3-part, 4-part, alignment, refusals)')


def test_dual_boot_store_script():
    script = PROJECT / 'installer/lib/install-dual-boot-store.sh'
    with tempfile.TemporaryDirectory(prefix='liuqin-dualstore-test-') as td:
        td = Path(td)
        serve = td / 'serve'
        serve.mkdir()
        fedora = make_synthetic_boot(2)
        hyperos = make_synthetic_boot(4)
        (serve / 'fedora.img').write_bytes(fedora)
        (serve / 'hyperos.img').write_bytes(hyperos)
        f_sha, h_sha = sha256_bytes(fedora), sha256_bytes(hyperos)

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=str(serve), **kw)
            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f'http://127.0.0.1:{srv.server_port}'
            # --check
            subprocess.run(
                ['sh', str(script), '--check',
                 'fedora', base + '/fedora.img', f_sha, str(len(fedora)),
                 'hyperos', base + '/hyperos.img', h_sha, str(len(hyperos))],
                check=True, capture_output=True, text=True,
            )
            # Only run live fetch if /bin/busybox exists on host (otherwise verify syntax + --check)
            if Path('/bin/busybox').is_file():
                mount = td / 'store'
                mount.mkdir()
                clean_env = {k: v for k, v in os.environ.items()
                             if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy')}
                res = subprocess.run(
                    ['sh', str(script), str(mount),
                     'fedora', base + '/fedora.img', f_sha, str(len(fedora)),
                     'hyperos', base + '/hyperos.img', h_sha, str(len(hyperos))],
                    env=clean_env, capture_output=True, text=True,
                )
                assert res.returncode == 0, f'rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr!r}'
                assert 'DUAL_BOOT_STORE_READY' in res.stdout
                reg = json.loads((mount / 'registry.json').read_text())
                assert reg['schema_version'] == 1 and reg['default_id'] == 'fedora'
                assert len(reg['systems']) == 2
                assert (mount / 'transactions').is_dir()
                assert f_sha in (mount / 'SHA256SUMS').read_text()
                assert h_sha in (mount / 'SHA256SUMS').read_text()
        finally:
            srv.shutdown()
            srv.server_close()
    print('PASS: install-dual-boot-store.sh validation and registry generation')


def test_fixed_recovery_builder_and_dry_run():
    prep = load_module('prep', PROJECT / 'tools/release/prepare-image.py')
    rec_ram = PROJECT / 'out/dual-boot/recovery-images/recovery-ram.img'
    with tempfile.TemporaryDirectory(prefix='liuqin-dual-dryrun-') as td:
        td = Path(td)
        if rec_ram.is_file() and shutil.which('avbtool') and shutil.which('openssl'):
            fixed = td / 'recovery-fixed.img'
            prep.build_fixed_recovery_image(rec_ram.read_bytes(), make_synthetic_dtbo(), fixed)
            assert fixed.stat().st_size == prep.RECOVERY_PARTITION_BYTES
            print('PASS: prepare-image.py build_fixed_recovery_image (100 MiB + AVB verify)')
        else:
            fixed = td / 'recovery-fixed.img'
            fixed.write_bytes(b'\x00' * prep.RECOVERY_PARTITION_BYTES)

        bundle = td / 'bundle'
        bundle.mkdir()
        boot_img = make_synthetic_boot(2)
        inst_img = make_synthetic_boot(2)
        and_img = make_synthetic_boot(4)
        rootfs = b'synthetic-rootfs'
        (bundle / 'boot.img').write_bytes(boot_img)
        (bundle / 'installer.img').write_bytes(inst_img)
        (bundle / 'rootfs.tar.gz').write_bytes(rootfs)
        (bundle / 'android-boot.img').write_bytes(and_img)
        shutil.copyfile(fixed, bundle / 'recovery-fixed.img')
        files = {n: hashlib.file_digest((bundle / n).open('rb'), 'sha256').hexdigest()
                 for n in ('boot.img', 'installer.img', 'rootfs.tar.gz', 'android-boot.img', 'recovery-fixed.img')}
        manifest = {
            'format': 'liuqin-bundle/1',
            'device': 'liuqin',
            'name': 'dual-test',
            'status': 'OFFLINE_BUILT',
            'kernel_release': '7.3.7-liuqin-upstream2',
            'supported_layouts': ['linux-only', 'dual-boot'],
            'files': files,
            'requires_local_preparation': False,
        }
        (bundle / 'bundle.json').write_text(json.dumps(manifest, indent=2))

        fake_fb = td / 'fake-fastboot'
        fake_fb.write_text(
            '#!/bin/sh\n'
            'case "$*" in\n'
            '  *"getvar product"*) echo "product: liuqin" >&2 ;;\n'
            '  *"getvar unlocked"*) echo "unlocked: yes" >&2 ;;\n'
            '  *"getvar partition-size:userdata"*) echo "partition-size:userdata: 0x3800000000" >&2 ;;\n'
            '  *"getvar partition-size:boot_a"*) echo "partition-size:boot_a: 0xc000000" >&2 ;;\n'
            '  *"getvar partition-size:boot_b"*) echo "partition-size:boot_b: 0xc000000" >&2 ;;\n'
            '  *"getvar partition-size:recovery_a"*) echo "partition-size:recovery_a: 0x6400000" >&2 ;;\n'
            '  *"getvar max-download-size"*) echo "max-download-size: 0x20000000" >&2 ;;\n'
            '  *) echo "unexpected fastboot write: $*" >&2; exit 99 ;;\n'
            'esac\n'
        )
        fake_fb.chmod(0o755)

        res = subprocess.run([
            sys.executable, str(PROJECT / 'installer/install.py'),
            '--bundle', str(bundle),
            '--layout', 'dual-boot',
            '--serial', 'TESTSERIAL',
            '--backup', str(td / 'backup'),
            '--erase-userdata',
            '--allow-unverified',
            '--fastboot', str(fake_fb),
            '--dry-run',
        ], check=True, capture_output=True, text=True)
        out = res.stdout
        assert 'linux_boot' in out and 'linux_root' in out, out
        assert 'DUAL-BOOT-STORE linux_boot fedora' in out, out
        assert 'recovery_a' in out and 'DRY-RUN COMPLETE' in out, out

        # Single-boot dry-run must also still succeed on the SAME dual-capable bundle!
        res2 = subprocess.run([
            sys.executable, str(PROJECT / 'installer/install.py'),
            '--bundle', str(bundle),
            '--layout', 'linux-only',
            '--serial', 'TESTSERIAL',
            '--backup', str(td / 'backup2'),
            '--erase-userdata',
            '--allow-unverified',
            '--fastboot', str(fake_fb),
            '--dry-run',
        ], check=True, capture_output=True, text=True)
        assert 'DRY-RUN COMPLETE' in res2.stdout and 'DUAL-BOOT-STORE' not in res2.stdout

        # 128 GB tablet (userdata 105.8 GiB != 256 GB reference) with default dual-boot
        # (no --root-size -> linux_root absorbs remainder) MUST pass confirm_plan.
        fake_fb_128 = td / 'fake-fastboot-128'
        fake_fb_128.write_text(
            fake_fb.read_text().replace('0x3800000000', '0x1a75c00000')
        )
        fake_fb_128.chmod(0o755)
        res3 = subprocess.run([
            sys.executable, str(PROJECT / 'installer/install.py'),
            '--bundle', str(bundle),
            '--layout', 'dual-boot',
            '--android-size', '50%',
            '--serial', 'TESTSERIAL',
            '--backup', str(td / 'backup3'),
            '--erase-userdata',
            '--allow-unverified',
            '--fastboot', str(fake_fb_128),
            '--dry-run',
        ], check=True, capture_output=True, text=True)
        assert 'DRY-RUN COMPLETE' in res3.stdout, res3.stdout
    print('PASS: install.py --layout dual-boot (128GB/256GB) and --layout linux-only dry-run')


def test_backup_partition_fallback_and_initramfs_partlabels():
    inst = load_module('inst', PROJECT / 'installer/install.py')
    init_text = (PROJECT / 'initramfs/init').read_text(encoding='utf-8')
    assert "storage_installer_optional='recovery_a recovery_b userdata linux_boot linux_root linux_home'" in init_text
    assert '/mnt/root' in init_text

    import base64 as _b64
    sample = b'FAKE_RECOVERY_A_BYTES_1234567890'
    sample_sha = sha256_bytes(sample)
    calls = []

    def fake_remote(cmd, timeout=60):
        calls.append(cmd)
        if '/dev/disk/by-partlabel/recovery_a' in cmd:
            raise RuntimeError('remote command failed (1)')
        if 'PARTNAME=recovery_a' in cmd:
            return b'/dev/sde28\n'
        if 'base64 /dev/sde28' in cmd:
            return _b64.b64encode(sample) + b'\n'
        if 'sha256sum /dev/sde28' in cmd:
            return (sample_sha + '  /dev/sde28\n').encode()
        raise AssertionError('unexpected remote command: ' + cmd)

    with tempfile.TemporaryDirectory(prefix='liuqin-bkp-fallback-') as td:
        bkp = Path(td)
        digest = inst.backup_partition(fake_remote, bkp, 'recovery_a')
        assert digest == sample_sha
        assert (bkp / 'recovery_a.img').read_bytes() == sample
    print('PASS: initramfs recovery_a partlabel list and backup_partition sysfs fallback')


if __name__ == '__main__':
    test_layout_engine()
    test_dual_boot_store_script()
    test_fixed_recovery_builder_and_dry_run()
    test_backup_partition_fallback_and_initramfs_partlabels()
    print('ALL DUAL-BOOT INSTALLER TESTS PASSED')
