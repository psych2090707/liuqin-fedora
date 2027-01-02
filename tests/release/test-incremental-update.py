#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline regression tests for Tianma/CSOT touch selection, NFT FIB config,
and the non-destructive incremental update pipeline (export -> prepare -> PC dry-run
-> apply-update-root.sh -> on-device liuqin-apply-update apply & rollback).

Never accesses a real device or modifies the workspace.
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile

PROJECT = Path(__file__).resolve().parents[2]
PREPARE = PROJECT / 'tools/release/prepare-image.py'
INSTALL_ENTRY = PROJECT / 'installer/liuqin-install.py'
APPLY_ROOT_SH = PROJECT / 'installer/lib/apply-update-root.sh'
APPLY_DEVICE = PROJECT / 'tools/liuqin-apply-update'
FAKE_FASTBOOT = PROJECT / 'tests/installer/fake-fastboot'


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def make_cpio_gz(files: dict[str, bytes]) -> bytes:
    buf = bytearray()
    for name, payload in files.items():
        rawname = name.encode() + b'\0'
        fields = [0, 0o100644, 0, 0, 1, 0, len(payload), 0, 0, 0, 0, len(rawname), 0]
        buf.extend(b'070701' + ''.join(f'{v:08x}' for v in fields).encode() + rawname)
        buf.extend(b'\0' * (-len(buf) % 4))
        buf.extend(payload)
        buf.extend(b'\0' * (-len(buf) % 4))
    trailer = b'TRAILER!!!\0'
    fields = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(trailer), 0]
    buf.extend(b'070701' + ''.join(f'{v:08x}' for v in fields).encode() + trailer)
    buf.extend(b'\0' * (-len(buf) % 512))
    return gzip.compress(bytes(buf), compresslevel=6, mtime=0)


def make_android_boot(header_version: int, kernel: bytes, ramdisk: bytes, dtb: bytes) -> bytes:
    hdr = bytearray(4096)
    hdr[0:8] = b'ANDROID!'
    struct.pack_into('<I', hdr, 8, len(kernel))
    struct.pack_into('<I', hdr, 16, len(ramdisk))
    struct.pack_into('<I', hdr, 36, 4096)
    struct.pack_into('<I', hdr, 40, header_version)
    if header_version == 2:
        struct.pack_into('<I', hdr, 1632, 0)
        struct.pack_into('<Q', hdr, 1636, 0)
        struct.pack_into('<I', hdr, 1644, 1660)
        struct.pack_into('<I', hdr, 1648, len(dtb))
        checksum = hashlib.sha1()
        for payload in (kernel, ramdisk, b'', b'', dtb):
            checksum.update(payload)
            checksum.update(struct.pack('<I', len(payload)))
        hdr[576:608] = checksum.digest().ljust(32, b'\0')
    out = bytearray(hdr)
    for part in (kernel, ramdisk, dtb):
        if part:
            out.extend(part)
            out.extend(b'\0' * (-len(part) % 4096))
    return bytes(out)


def make_tar_gz(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, 'w:gz') as tf:
        for rel, data in members.items():
            ti = tarfile.TarInfo(rel)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))


def test_kernel_patch_and_config_guards() -> None:
    series = (PROJECT / 'kernel/experiments/linux-7.3.7/patches/series').read_text(encoding='utf-8')
    assert '0037-nt36523-panel-module-firmware.patch' in series, 'Tianma/CSOT patch missing from 7.3.7 series'
    patch = (PROJECT / 'kernel/experiments/linux-7.3.7/patches/0037-nt36523-panel-module-firmware.patch').read_text(encoding='utf-8')
    for token in (
        'mdss_dsi_m81_36_02_0a',
        'mdss_dsi_m81_42_02_0b',
        'LIUQIN_TOUCH_FW_TM',
        'LIUQIN_TOUCH_FW_CSOT',
        'novatek/liuqin/novatek_nt36532_m81_fw_tm.bin',
        'novatek/liuqin/novatek_nt36532_m81_fw_csot.bin',
    ):
        assert token in patch, f'missing expected token {token} in 0037 patch'

    cfg = (PROJECT / 'kernel/experiments/linux-7.3.7/experiment.config').read_text(encoding='utf-8')
    for sym in ('CONFIG_NFT_FIB=m', 'CONFIG_NFT_FIB_IPV4=m', 'CONFIG_NFT_FIB_IPV6=m', 'CONFIG_NFT_FIB_INET=m'):
        assert sym in cfg, f'missing {sym} in 7.3.7 experiment.config'
    print('PASS: kernel Tianma/CSOT touch patch & NFT FIB config guards')


def test_incremental_update_roundtrip_and_apply() -> None:
    with tempfile.TemporaryDirectory(prefix='liuqin-upd-test-') as td:
        work = Path(td)
        fw_dir = work / 'firmware'
        (fw_dir / 'novatek/liuqin').mkdir(parents=True)
        fw_csot = b'FAKE_CSOT_TOUCH_FW_PAYLOAD_0123456789'
        fw_tm = b'FAKE_TIANMA_TOUCH_FW_PAYLOAD_9876543210'
        (fw_dir / 'novatek/liuqin/novatek_nt36532_m81_fw_csot.bin').write_bytes(fw_csot)
        (fw_dir / 'novatek/liuqin/novatek_nt36532_m81_fw_tm.bin').write_bytes(fw_tm)
        fw_manifest = work / 'firmware.manifest'
        fw_manifest.write_text(
            f'{sha256_bytes(fw_csot)}  /usr/lib/firmware/novatek/liuqin/novatek_nt36532_m81_fw_csot.bin\n'
            f'{sha256_bytes(fw_tm)}  /usr/lib/firmware/novatek/liuqin/novatek_nt36532_m81_fw_tm.bin\n',
            encoding='utf-8',
        )

        # Synthetic private boot, installer, recovery-ram with vendor firmware inside ramdisk
        priv = work / 'private'
        priv.mkdir()
        ramdisk = make_cpio_gz({
            'init': b'#!/bin/sh\necho init\n',
            'lib/firmware/novatek/liuqin/novatek_nt36532_m81_fw_csot.bin': fw_csot,
            'lib/firmware/novatek/liuqin/novatek_nt36532_m81_fw_tm.bin': fw_tm,
        })
        boot_img = priv / 'boot.img'
        inst_img = priv / 'installer.img'
        rec_img = priv / 'recovery-ram.img'
        boot_img.write_bytes(make_android_boot(2, b'NEW_KERNEL_737_U3' * 64, ramdisk, b'DTB_BLOB' * 32))
        inst_img.write_bytes(make_android_boot(2, b'INST_KERNEL_737_U3' * 64, ramdisk, b'DTB_BLOB' * 32))
        rec_img.write_bytes(make_android_boot(2, b'REC_KERNEL_737_U3' * 64, ramdisk, b'DTB_BLOB' * 32))

        krel = '7.3.7-liuqin-upstream3'
        modules_tgz = priv / 'kernel-modules.tar.gz'
        make_tar_gz(modules_tgz, {
            f'usr/lib/modules/{krel}/modules.dep': b'new-dep\n',
            f'usr/lib/modules/{krel}/kernel/test.ko': b'NEW_MODULE_BYTES',
        })
        overlay_tgz = priv / 'rootfs-overlay.tar.gz'
        make_tar_gz(overlay_tgz, {
            'etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules': b'// updated polkit rule with suspend-multiple-sessions\n',
        })
        rpms_dir = priv / 'rpms'
        rpms_dir.mkdir()
        (rpms_dir / 'liuqin-audio-0.6.4-1.fc45.aarch64.rpm').write_bytes(b'\xed\xab\xee\xdbFAKE_RPM_AUDIO')
        (rpms_dir / 'mutter-51.2-1.fc45.liuqin1.aarch64.rpm').write_bytes(b'\xed\xab\xee\xdbFAKE_RPM_MUTTER')

        # Negative test 4: export-update refuses liuqin-firmware inside --rpms
        bad_rpms_dir = priv / 'bad-rpms'
        bad_rpms_dir.mkdir()
        (bad_rpms_dir / 'liuqin-firmware-0.6.0-1.fc45.aarch64.rpm').write_bytes(b'\xed\xab\xee\xdbVENDOR_FW')
        bad4 = subprocess.run([
            sys.executable, str(PREPARE), 'export-update',
            '--update-id', 'test-bad4', '--summary', 'bad',
            '--rpms', str(bad_rpms_dir), '--out', str(work / 'out-bad4'),
        ], capture_output=True, text=True)
        assert bad4.returncode != 0, 'export-update must reject liuqin-firmware in --rpms'

        # Negative test 1: export-update refuses --boot without --modules
        bad1 = subprocess.run([
            sys.executable, str(PREPARE), 'export-update',
            '--update-id', 'test-bad1', '--summary', 'bad',
            '--boot', str(boot_img), '--kernel-release', krel, '--kernel-build-id', 'deadbeef',
            '--firmware', str(fw_dir), '--firmware-manifest', str(fw_manifest),
            '--out', str(work / 'out-bad1'),
        ], capture_output=True, text=True)
        assert bad1.returncode != 0, 'export-update must reject --boot without --modules'

        # Negative test 2: export-update refuses overlay touching /home or /etc/shadow
        bad_ovl = priv / 'bad-overlay.tar.gz'
        make_tar_gz(bad_ovl, {'etc/shadow': b'root::0::::::\n'})
        bad2 = subprocess.run([
            sys.executable, str(PREPARE), 'export-update',
            '--update-id', 'test-bad2', '--summary', 'bad',
            '--overlay', str(bad_ovl), '--out', str(work / 'out-bad2'),
        ], capture_output=True, text=True)
        assert bad2.returncode != 0, 'export-update must reject overlay modifying /etc/shadow'

        # Negative test 3: export-update refuses modules archive escaping usr/lib/modules/<release>
        bad_mod = priv / 'bad-modules.tar.gz'
        make_tar_gz(bad_mod, {'home/user/evil.txt': b'nope'})
        bad3 = subprocess.run([
            sys.executable, str(PREPARE), 'export-update',
            '--update-id', 'test-bad3', '--summary', 'bad',
            '--boot', str(boot_img), '--modules', str(bad_mod),
            '--kernel-release', krel, '--kernel-build-id', 'deadbeef',
            '--firmware', str(fw_dir), '--firmware-manifest', str(fw_manifest),
            '--out', str(work / 'out-bad3'),
        ], capture_output=True, text=True)
        assert bad3.returncode != 0, 'export-update must reject modules escaping usr/lib/modules/<release>'

        # 1. Export public incremental update base (firmware-free)
        pub_base = work / 'public-update-base'
        subprocess.run([
            sys.executable, str(PREPARE), 'export-update',
            '--update-id', 'v0.2.0-beta.2-test',
            '--summary', 'Tianma touch fix + NFT FIB',
            '--boot', str(boot_img),
            '--installer', str(inst_img),
            '--recovery-ram', str(rec_img),
            '--modules', str(modules_tgz),
            '--rpms', str(rpms_dir),
            '--overlay', str(overlay_tgz),
            '--kernel-release', krel,
            '--kernel-build-id', 'cafebabe12345678',
            '--firmware', str(fw_dir),
            '--firmware-manifest', str(fw_manifest),
            '--out', str(pub_base),
        ], check=True)
        assert fw_csot not in (pub_base / 'boot.base.img').read_bytes()
        assert fw_tm not in (pub_base / 'boot.base.img').read_bytes()
        assert fw_tm not in (pub_base / 'recovery-ram.base.img').read_bytes()

        # 2. Verify public incremental update base
        subprocess.run([sys.executable, str(PREPARE), 'verify-update', '--base', str(pub_base)], check=True)

        # 3. Prepare private local update bundle via liuqin-install.py (no password prompt!)
        prepared = work / 'prepared-update'
        subprocess.run([
            sys.executable, str(INSTALL_ENTRY), 'prepare-update',
            '--base', str(pub_base), '--firmware', str(fw_dir), '--out', str(prepared),
        ], check=True)
        assert sha256_file(prepared / 'boot.img') == sha256_file(boot_img), 'boot.img roundtrip mismatch'
        assert sha256_file(prepared / 'installer.img') == sha256_file(inst_img), 'installer.img roundtrip mismatch'
        assert sha256_file(prepared / 'recovery-ram.img') == sha256_file(rec_img), 'recovery-ram.img roundtrip mismatch'
        print('PASS: export-update -> verify-update -> prepare-update lossless roundtrip')

        # 4. PC-side liuqin-install.py update --check and --dry-run (with fake-fastboot)
        report_file = work / 'update-report.json'
        subprocess.run([
            sys.executable, str(INSTALL_ENTRY), 'update',
            '--bundle', str(prepared), '--check', '--report', str(report_file),
        ], check=True)
        assert json.loads(report_file.read_text())['ok'] is True

        fb_log = work / 'fake-fastboot.log'
        fb_fixture = work / 'fake-fastboot.fixture'
        fb_fixture.write_text(
            'serial=TESTLIUQIN01\n'
            'product=liuqin\n'
            'unlocked=yes\n'
            'current-slot=a\n'
            'boot_a=0xc000000\n'
            'boot_b=0xc000000\n'
            'recovery_a=0x6400000\n'
            'max-download-size=0x30000000\n',
            encoding='utf-8',
        )
        env = dict(os.environ, FAKE_FASTBOOT_LOG=str(fb_log),
                   FAKE_FASTBOOT_FIXTURE=str(fb_fixture),
                   FAKE_FASTBOOT_REFUSE_WRITES='1')
        subprocess.run([
            sys.executable, str(INSTALL_ENTRY), 'update',
            '--fastboot', str(FAKE_FASTBOOT),
            '--bundle', str(prepared),
            '--serial', 'TESTLIUQIN01',
            '--backup', str(work / 'pc-backup'),
            '--dry-run',
            '--report', str(report_file),
        ], check=True, env=env)
        assert json.loads(report_file.read_text())['dry_run'] is True
        assert 'WROTE' not in fb_log.read_text() and 'REFUSED' not in fb_log.read_text()
        print('PASS: liuqin-install.py update --check and --dry-run (read-only Fastboot)')

        # 5. Simulate device-side apply-update-root.sh (dual-boot layout)
        fake_root = work / 'fake-root'
        (fake_root / 'etc/polkit-1/rules.d').mkdir(parents=True)
        (fake_root / 'home/user').mkdir(parents=True)
        (fake_root / 'usr/lib/modules/7.3.7-liuqin-upstream2').mkdir(parents=True)
        (fake_root / 'etc/os-release').write_text('ID=fedora\n', encoding='utf-8')
        (fake_root / 'etc/shadow').write_text('user:$6$keepme:20762::99999:7:::\n', encoding='utf-8')
        (fake_root / 'etc/liuqin-slpi-disabled').write_text('keep\n', encoding='utf-8')
        (fake_root / 'home/user/notes.txt').write_text('my precious user data\n', encoding='utf-8')
        (fake_root / 'usr/lib/modules/7.3.7-liuqin-upstream2/old.ko').write_bytes(b'OLD_KO')
        (fake_root / 'etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules').write_text('// old rule\n', encoding='utf-8')

        fake_store = work / 'fake-linux-boot'
        (fake_store / 'systems/fedora').mkdir(parents=True)
        (fake_store / 'systems/hyperos').mkdir(parents=True)
        old_fed_boot = make_android_boot(2, b'OLD_FEDORA_BOOT' * 32, b'OLD_RD', b'OLD_DTB')
        hyperos_boot = make_android_boot(4, b'STOCK_HYPEROS_BOOT' * 32, b'HYP_RD', b'')
        (fake_store / 'systems/fedora/boot.img').write_bytes(old_fed_boot)
        (fake_store / 'systems/hyperos/boot.img').write_bytes(hyperos_boot)
        hyperos_sha = sha256_bytes(hyperos_boot)
        (fake_store / 'registry.json').write_text(json.dumps({
            'schema_version': 1,
            'default_id': 'fedora',
            'systems': [
                {'id': 'fedora', 'name': 'Fedora 45', 'type': 'linux', 'partition': 'linux_root',
                 'filesystem': 'ext4', 'image': 'systems/fedora/boot.img',
                 'boot_sha256': sha256_bytes(old_fed_boot), 'boot_bytes': len(old_fed_boot), 'header_version': 2},
                {'id': 'hyperos', 'name': 'HyperOS', 'type': 'android', 'partition': 'userdata',
                 'filesystem': 'f2fs', 'image': 'systems/hyperos/boot.img',
                 'boot_sha256': hyperos_sha, 'boot_bytes': len(hyperos_boot), 'header_version': 4},
            ],
        }, indent=2) + '\n', encoding='utf-8')
        (fake_store / 'SHA256SUMS').write_text(
            f'{sha256_bytes(old_fed_boot)}  systems/fedora/boot.img\n'
            f'{hyperos_sha}  systems/hyperos/boot.img\n',
            encoding='utf-8',
        )

        fake_boot_a = work / 'boot_a.img'
        fake_boot_b = work / 'boot_b.img'
        fake_boot_size = 256 * 1024
        fake_boot_a.write_bytes(old_fed_boot + b'\0' * (fake_boot_size - len(old_fed_boot)))
        fake_boot_b.write_bytes(old_fed_boot + b'\0' * (fake_boot_size - len(old_fed_boot)))

        fake_rpm_log = work / 'fake-rpm.log'
        fake_rpm = work / 'fake-rpm'
        fake_rpm.write_text(
            '#!/bin/sh\n'
            f'printf "%s\\n" "$*" >> "{fake_rpm_log}"\n'
            'if [ "$1" = "-qa" ]; then printf "liuqin-audio\\tliuqin-audio-0.6.3-1.fc45.aarch64\\n"; fi\n',
            encoding='utf-8',
        )
        fake_rpm.chmod(0o755)

        res = subprocess.run([
            'sh', str(APPLY_ROOT_SH),
            '--update-id', 'v0.2.0-beta.2-test',
            '--kernel-release', krel,
            '--modules-url', str(prepared / 'kernel-modules.tar.gz'),
            '--modules-sha256', sha256_file(prepared / 'kernel-modules.tar.gz'),
            '--rpms-url', str(prepared / 'rpm-updates.tar.gz'),
            '--rpms-sha256', sha256_file(prepared / 'rpm-updates.tar.gz'),
            '--rpm-cmd', str(fake_rpm),
            '--overlay-url', str(prepared / 'rootfs-overlay.tar.gz'),
            '--overlay-sha256', sha256_file(prepared / 'rootfs-overlay.tar.gz'),
            '--boot-url', str(prepared / 'boot.img'),
            '--boot-sha256', sha256_file(prepared / 'boot.img'),
            '--root-dir', str(fake_root),
            '--boot-store-dir', str(fake_store),
            '--boot-a-dev', str(fake_boot_a),
        ], check=True, capture_output=True, text=True)
        assert 'LAYOUT=dual-boot' in res.stdout
        assert 'BOOT_A_HEADER_VERSION=2' in res.stdout
        assert 'RPMS_INSTALLED=yes' in res.stdout
        assert 'UPDATE_ROOT_APPLIED' in res.stdout
        assert 'liuqin-audio-0.6.4-1.fc45.aarch64.rpm' in fake_rpm_log.read_text()
        assert 'mutter-51.2-1.fc45.liuqin1.aarch64.rpm' in fake_rpm_log.read_text()
        assert (fake_root / 'var/lib/liuqin-updates/v0.2.0-beta.2-test/backup/rpm-before.tsv').is_file()
        assert (fake_root / 'home/user/notes.txt').read_text() == 'my precious user data\n'
        assert (fake_root / 'etc/shadow').read_text() == 'user:$6$keepme:20762::99999:7:::\n'
        assert (fake_root / 'usr/lib/modules/7.3.7-liuqin-upstream2/old.ko').read_bytes() == b'OLD_KO'
        assert (fake_root / f'usr/lib/modules/{krel}/kernel/test.ko').read_bytes() == b'NEW_MODULE_BYTES'
        assert 'suspend-multiple-sessions' in (fake_root / 'etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules').read_text()
        assert sha256_file(fake_store / 'systems/hyperos/boot.img') == hyperos_sha
        assert sha256_file(fake_store / 'systems/fedora/boot.img') == sha256_file(boot_img)
        print('PASS: apply-update-root.sh preserves /home, /etc/shadow, old modules, and HyperOS')

        # 6. Simulate on-device tools/liuqin-apply-update (--dry-run -> --apply -> --rollback)
        dev_root = work / 'dev-root'
        (dev_root / 'etc/polkit-1/rules.d').mkdir(parents=True)
        (dev_root / 'home/user').mkdir(parents=True)
        (dev_root / 'usr/lib/modules/7.3.7-liuqin-upstream2').mkdir(parents=True)
        (dev_root / 'home/user/doc.txt').write_text('keep me safe\n', encoding='utf-8')
        (dev_root / 'etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules').write_text('// before\n', encoding='utf-8')
        (dev_root / 'usr/lib/modules/7.3.7-liuqin-upstream2/old.ko').write_bytes(b'OLD_KO')

        dev_store = work / 'dev-linux-boot'
        (dev_store / 'systems/fedora').mkdir(parents=True)
        (dev_store / 'systems/hyperos').mkdir(parents=True)
        (dev_store / 'systems/fedora/boot.img').write_bytes(old_fed_boot)
        (dev_store / 'systems/hyperos/boot.img').write_bytes(hyperos_boot)
        (dev_store / 'registry.json').write_text((fake_store / 'registry.json').read_text(), encoding='utf-8')
        # Reset registry.json fedora sha back to old_fed_boot
        reg = json.loads((dev_store / 'registry.json').read_text())
        reg['systems'][0]['boot_sha256'] = sha256_bytes(old_fed_boot)
        reg['systems'][0]['boot_bytes'] = len(old_fed_boot)
        (dev_store / 'registry.json').write_text(json.dumps(reg, indent=2) + '\n', encoding='utf-8')
        (dev_store / 'SHA256SUMS').write_text(
            f'{sha256_bytes(old_fed_boot)}  systems/fedora/boot.img\n{hyperos_sha}  systems/hyperos/boot.img\n',
            encoding='utf-8',
        )

        dev_boot_a = work / 'dev_boot_a.img'
        dev_boot_b = work / 'dev_boot_b.img'
        orig_a_bytes = old_fed_boot + b'\0' * (fake_boot_size - len(old_fed_boot))
        dev_boot_a.write_bytes(orig_a_bytes)
        dev_boot_b.write_bytes(orig_a_bytes)

        common = [
            sys.executable, str(APPLY_DEVICE), '--skip-device-check',
            '--rpm-cmd', str(fake_rpm),
            '--root', str(dev_root), '--boot-store', str(dev_store),
            '--boot-a-dev', str(dev_boot_a), '--boot-b-dev', str(dev_boot_b),
            '--boot-size', str(fake_boot_size),
        ]
        subprocess.run([*common, '--bundle', str(prepared), '--dry-run'], check=True)
        assert dev_boot_a.read_bytes() == orig_a_bytes, '--dry-run must not write boot_a'

        subprocess.run([*common, '--bundle', str(prepared), '--apply'], check=True)
        expected_new_a = boot_img.read_bytes() + b'\0' * (fake_boot_size - boot_img.stat().st_size)
        assert dev_boot_a.read_bytes() == expected_new_a, 'boot_a not updated as expected'
        assert dev_boot_b.read_bytes() == orig_a_bytes, 'boot_b fallback must stay untouched by default'
        assert (dev_root / 'home/user/doc.txt').read_text() == 'keep me safe\n'
        assert (dev_root / 'usr/lib/modules/7.3.7-liuqin-upstream2/old.ko').read_bytes() == b'OLD_KO'
        assert (dev_root / f'usr/lib/modules/{krel}/kernel/test.ko').read_bytes() == b'NEW_MODULE_BYTES'
        assert sha256_file(dev_store / 'systems/hyperos/boot.img') == hyperos_sha
        assert sha256_file(dev_store / 'systems/fedora/boot.img') == sha256_file(boot_img)

        # Rollback must restore boot_a, LIUQIN_BOOT Fedora image, and overlay byte-for-byte
        bkp_dir = dev_root / 'var/lib/liuqin-updates/v0.2.0-beta.2-test/backup'
        subprocess.run([*common, '--rollback', str(bkp_dir)], check=True)
        assert dev_boot_a.read_bytes() == orig_a_bytes, 'rollback did not restore boot_a'
        assert sha256_file(dev_store / 'systems/fedora/boot.img') == sha256_bytes(old_fed_boot)
        assert (dev_root / 'etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules').read_text() == '// before\n'
        assert sha256_file(dev_store / 'systems/hyperos/boot.img') == hyperos_sha

        # Guard: if boot_a currently holds HyperOS (v4), --apply must leave boot_a on HyperOS
        orig_hyp_a = hyperos_boot + b'\0' * (fake_boot_size - len(hyperos_boot))
        dev_boot_a.write_bytes(orig_hyp_a)
        bkp_dir.parent.rename(work / 'old-state')
        subprocess.run([*common, '--bundle', str(prepared), '--apply'], check=True)
        assert dev_boot_a.read_bytes() == orig_hyp_a, 'boot_a holding HyperOS must not be overwritten without --force-boot-a'
        assert sha256_file(dev_store / 'systems/fedora/boot.img') == sha256_file(boot_img)
        print('PASS: tools/liuqin-apply-update apply, HyperOS boot_a guard, and rollback')

        # 7. Test `prepare --update-base` offline patching of a full public base
        full_base = work / 'full-base'
        full_base.mkdir()
        old_boot_base = make_android_boot(2, b'OLD_KERNEL', make_cpio_gz({'init': b'old-init'}), b'OLD_DTB')
        old_inst_base = make_android_boot(2, b'OLD_KERNEL', make_cpio_gz({'init': b'old-inst'}), b'OLD_DTB')
        (full_base / 'boot.base.img').write_bytes(old_boot_base)
        (full_base / 'installer.base.img').write_bytes(old_inst_base)
        # Build minimal rootfs.base.tar.gz with etc/shadow, public-image.json, and SELinux xattr
        rootfs_base_tar = full_base / 'rootfs.base.tar.gz'
        with gzip.GzipFile(rootfs_base_tar, 'wb', mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as tf:
                for rel, body, xsel in (
                    ('./etc/shadow', b'root:!locked:20000::::::\nuser:!locked:20000::::::\n', 'system_u:object_r:shadow_t:s0\x00'),
                    ('./usr/share/liuqin/public-image.json', b'{"requires_local_preparation": true}\n', 'system_u:object_r:usr_t:s0\x00'),
                    ('./etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules', b'// old\n', 'system_u:object_r:etc_t:s0\x00'),
                ):
                    ti = tarfile.TarInfo(rel)
                    ti.size = len(body)
                    ti.mode = 0o644
                    ti.pax_headers = {'SCHILY.xattr.security.selinux': xsel}
                    tf.addfile(ti, io.BytesIO(body))
        base_files = {n: sha256_file(full_base / n) for n in ('boot.base.img', 'installer.base.img', 'rootfs.base.tar.gz')}
        (full_base / 'image.json').write_text(json.dumps({
            'format': 'liuqin-public-base/1', 'device': 'liuqin', 'release': '45',
            'desktop': 'gnome', 'desktop_user': 'user', 'kernel_release': krel,
            'rootfs_restore': [], 'ramdisk_restore': {'boot.img': [], 'installer.img': []},
            'files': base_files,
        }, indent=2) + '\n', encoding='utf-8')
        pw_file = work / 'pw.txt'
        pw_file.write_text('TestPass1234\n', encoding='utf-8')
        pw_file.chmod(0o600)
        patched_out = work / 'prepared-patched'
        subprocess.run([
            sys.executable, str(INSTALL_ENTRY), 'prepare',
            '--base', str(full_base),
            '--update-base', str(pub_base),
            '--firmware', str(fw_dir),
            '--password-file', str(pw_file),
            '--out', str(patched_out),
        ], check=True)
        patched_bundle = json.loads((patched_out / 'bundle.json').read_text())
        assert patched_bundle['update_applied'] == 'v0.2.0-beta.2-test'
        # boot.img and installer.img must match the updated versions from upd_base, NOT old_boot_base
        assert sha256_file(patched_out / 'boot.img') == sha256_file(boot_img)
        assert sha256_file(patched_out / 'installer.img') == sha256_file(inst_img)
        # Overlay content must be merged into rootfs.tar.gz while preserving SELinux xattr on replaced file
        with tarfile.open(patched_out / 'rootfs.tar.gz', 'r:gz') as tf:
            by_name = {m.name.lstrip('./'): (m, tf.extractfile(m).read() if m.isreg() else b'') for m in tf}
        assert b'suspend-multiple-sessions' in by_name['etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules'][1]
        assert by_name['etc/polkit-1/rules.d/49-liuqin-lid-suspend.rules'][0].pax_headers.get('SCHILY.xattr.security.selinux') == 'system_u:object_r:etc_t:s0\x00'
        assert b'$6$' in by_name['etc/shadow'][1]
        print('PASS: prepare --update-base merges updated boot/installer and rootfs overlay offline')


if __name__ == '__main__':
    test_kernel_patch_and_config_guards()
    test_incremental_update_roundtrip_and_apply()
    print('ALL INCREMENTAL UPDATE & KERNEL GUARD TESTS PASSED')
