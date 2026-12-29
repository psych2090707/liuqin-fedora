#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Apply a prepared incremental update to an already-installed liuqin tablet over USB.

Non-destructive by construction:
  * NEVER edits GPT, NEVER wipes userdata, NEVER formats linux_root/linux_boot,
    and NEVER touches /home or /etc/shadow.
  * Works for both single-boot (linux-only) and Route 3 dual-boot tablets,
    including tablets whose touch or desktop login is currently broken.
  * Default mode is --check (offline bundle verification only).
  * --dry-run runs read-only Fastboot identity/slot/size checks and prints every
    planned step without writing to the tablet.
  * Real writes require --yes-write-device, --serial, and a new --backup DIR.
"""
import argparse
import functools
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent
RECOVERY_PARTITION_BYTES = 104857600
REPORT_FORMAT = 'liuqin-update-report/1'


def _load_install_module():
    spec = importlib.util.spec_from_file_location('liuqin_install_core', HERE / 'install.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load_install_module()


def sha256_file(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def getvar(fastboot, name: str) -> str | None:
    out = fastboot('getvar', name)
    match = re.search(re.escape(name) + r':\s*(\S+)', out)
    return match.group(1) if match else None


def start_http_server(stage_dir: Path, host_address: str | None, device_address: str, port: int):
    if not host_address:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((device_address, 80))
            host_address = sock.getsockname()[0]
        finally:
            sock.close()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(stage_dir))
    server = http.server.ThreadingHTTPServer((host_address, port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, host_address, server.server_address[1]


def wait_for_fastboot(fastboot, timeout: int = 90) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if getvar(fastboot, 'product') == 'liuqin':
                return
        except (OSError, subprocess.SubprocessError):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError('tablet did not return to Fastboot within timeout')
        time.sleep(2)


def check_android_v2(path: Path) -> None:
    hdr = path.read_bytes()[:64]
    if len(hdr) < 64 or hdr[:8] != b'ANDROID!':
        raise RuntimeError(f'{path.name}: not an Android boot image')
    ver = struct.unpack_from('<I', hdr, 40)[0]
    if ver != 2:
        raise RuntimeError(f'{path.name}: expected Android boot header v2, got v{ver}')


def load_verified_bundle(bundle_dir: Path) -> dict:
    manifest_path = bundle_dir / 'update-bundle.json'
    if not manifest_path.is_file():
        if (bundle_dir / 'update.json').is_file():
            raise RuntimeError(
                'this is a public update base; run `liuqin-install.py prepare-update` first '
                'to restore local vendor firmware —— 请先运行 prepare-update 补齐本地固件')
        raise RuntimeError('update-bundle.json missing in ' + str(bundle_dir))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('format') != 'liuqin-update-bundle/1' or manifest.get('device') != 'liuqin':
        raise RuntimeError('unsupported incremental update bundle format')
    if manifest.get('requires_local_preparation'):
        raise RuntimeError('bundle still requires local preparation')
    components = manifest.get('components', {})
    files = manifest.get('files', {})
    if not components or not files:
        raise RuntimeError('incremental update bundle has no components')
    if 'boot' in components and 'kernel_modules' not in components:
        raise RuntimeError('update bundle with boot.img must carry paired kernel-modules.tar.gz')
    for name, expected in files.items():
        if '/' in name or name in ('', '.', '..'):
            raise RuntimeError('unsafe bundle filename: ' + name)
        path = bundle_dir / name
        if not path.is_file() or sha256_file(path) != expected:
            raise RuntimeError('update bundle checksum mismatch: ' + name)
    if 'boot' in components:
        check_android_v2(bundle_dir / components['boot'])
    if 'recovery_fixed' in components:
        rec = bundle_dir / components['recovery_fixed']
        if rec.stat().st_size != RECOVERY_PARTITION_BYTES:
            raise RuntimeError('recovery-fixed.img must be exactly 100 MiB')
    return manifest


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--bundle', type=Path, required=True,
                   help='prepared incremental update bundle directory (contains update-bundle.json)')
    p.add_argument('--installer-img', type=Path,
                   help='optional path to installer.img if the incremental bundle omits one')
    p.add_argument('--serial', help='Fastboot device serial number')
    p.add_argument('--fastboot', help='explicit fastboot executable path')
    p.add_argument('--backup', type=Path,
                   help='new directory for pre-update partition backups (boot_a, boot_b, recovery_a)')
    p.add_argument('--update-recovery', action='store_true',
                   help='also flash recovery-fixed.img to recovery_a (dual-boot only; recovery_b untouched)')
    p.add_argument('--also-update-boot-b', action='store_true',
                   help='also flash updated boot.img to boot_b (default keeps fallback slot untouched for rollback)')
    p.add_argument('--force-boot-a', action='store_true',
                   help='in dual-boot, overwrite boot_a even if it currently holds Android HyperOS')
    p.add_argument('--host-address', help='local IP on the USB gadget link (default: auto-detected)')
    p.add_argument('--device-address', default='192.168.7.1',
                   help='tablet IP in the RAM maintenance environment (default: 192.168.7.1)')
    p.add_argument('--http-port', type=int, default=0,
                   help='host HTTP port for serving update payloads (default: ephemeral)')
    p.add_argument('--check', action='store_true',
                   help='verify local update bundle only; no device access')
    p.add_argument('--dry-run', action='store_true',
                   help='read-only Fastboot checks and print planned non-destructive update steps')
    p.add_argument('--yes-write-device', action='store_true',
                   help='attended real device write (never edits GPT or wipes userdata/home)')
    p.add_argument('--yes', action='store_true', help='skip interactive YES prompt')
    p.add_argument('--report', type=Path, help='write machine-readable JSON progress report')
    return p, p.parse_args(argv)


def write_report(path, stage, ok=None, error=None, extra=None):
    if path is None:
        return
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {'format': REPORT_FORMAT, 'stage': stage, 'ok': ok}
    if error is not None:
        payload['error'] = error
    if extra:
        payload.update(extra)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def resolve_installer_img(bundle: Path, manifest: dict, explicit: Path | None) -> Path | None:
    if explicit is not None:
        p = explicit.expanduser().resolve()
        if not p.is_file():
            raise RuntimeError('--installer-img not found: ' + str(p))
        return p
    comp = manifest['components'].get('installer')
    if comp:
        return bundle / comp
    return None


def main(argv=None):
    parser, args = parse_args(argv)
    if args.dry_run and args.yes_write_device:
        parser.error('choose --dry-run or --yes-write-device, not both')
    bundle = args.bundle.expanduser().resolve()
    write_report(args.report, 'check')
    manifest = load_verified_bundle(bundle)
    components = manifest['components']
    update_id = manifest['update_id']

    if args.update_recovery and 'recovery_fixed' not in components:
        parser.error('--update-recovery requested, but bundle has no recovery-fixed.img; '
                     'rerun `liuqin-install.py prepare-update --stock-rom <ROM>` first')

    needs_ram = any(k in components for k in ('kernel_modules', 'rpm_updates', 'rootfs_overlay', 'boot'))
    installer_img = resolve_installer_img(bundle, manifest, args.installer_img)
    if needs_ram and installer_img is None:
        parser.error('incremental root/store update needs installer.img (either inside the bundle '
                     'or via --installer-img <path>)')

    if args.check or not (args.dry_run or args.yes_write_device):
        print(f'Incremental update {update_id} verified (no device accessed):')
        print(f'  summary: {manifest.get("summary", "")}')
        print(f'  kernel_release: {manifest.get("kernel_release")}')
        print(f'  components: {", ".join(sorted(components))}')
        print('  data safety: non-destructive (GPT, userdata, /home and /etc/shadow are NEVER modified)')
        write_report(args.report, 'complete', ok=True, extra={'update_id': update_id})
        return

    if not args.serial or not args.backup:
        parser.error('--serial and a new --backup DIR are required for --dry-run and --yes-write-device')
    backup = args.backup.expanduser().resolve()
    if backup.exists():
        parser.error('--backup must be a new directory: ' + str(backup))
    if backup == bundle or bundle in backup.parents:
        parser.error('--backup must be outside the served update bundle directory')
    if args.host_address:
        socket.inet_pton(socket.AF_INET, args.host_address)
    socket.inet_pton(socket.AF_INET, args.device_address)

    write_report(args.report, 'device-check')
    fastboot = core.make_fastboot(args, writes=bool(args.yes_write_device))
    core.device_identity(parser, fastboot)
    current_slot = getvar(fastboot, 'current-slot') or 'a'
    boot_bytes = int(getvar(fastboot, 'partition-size:boot_a') or '0', 16)
    boot_b_bytes = int(getvar(fastboot, 'partition-size:boot_b') or '0', 16)
    if boot_bytes <= 0 or boot_bytes != boot_b_bytes:
        raise RuntimeError(f'unexpected boot partition sizes: boot_a={boot_bytes}, boot_b={boot_b_bytes}')
    if args.update_recovery:
        rec_bytes = int(getvar(fastboot, 'partition-size:recovery_a') or '0', 16)
        if rec_bytes != RECOVERY_PARTITION_BYTES:
            raise RuntimeError(f'unexpected recovery_a size {rec_bytes} (expected {RECOVERY_PARTITION_BYTES})')

    if args.dry_run:
        print(f'DRY-RUN incremental update {update_id} (non-destructive; nothing written):')
        print(f'  device: liuqin ({args.serial}), current-slot={current_slot}, boot_bytes={boot_bytes}')
        print(f'  backup dir: {backup} (boot_a, boot_b' + (', recovery_a' if args.update_recovery else '') + ')')
        print(f'  1. fastboot -s {args.serial} boot {installer_img} (RAM maintenance shell)')
        print('  2. Mount existing LABEL=LIUQIN_ROOT (NO format, NO /home or /etc/shadow touch)')
        if 'kernel_modules' in components:
            print(f'  3. Install /usr/lib/modules/{manifest["kernel_release"]} (keeping previous modules for rollback)')
        if 'rpm_updates' in components:
            pkgs = manifest.get('rpm_packages', [])
            print(f'  3b. Install {len(pkgs) or "packaged"} RPM(s) inside chroot ({", ".join(pkgs)})')
        if 'rootfs_overlay' in components:
            print('  4. Back up overwritten files and apply rootfs-overlay.tar.gz')
        if 'boot' in components:
            print('  5. If dual-boot (LIUQIN_BOOT present), update systems/fedora/boot.img + registry.json + SHA256SUMS (HyperOS untouched)')
            print('  6. Reboot to Fastboot and flash zero-padded boot.img to active Fedora boot partition '
                  '(skipping boot_a if dual-boot currently holds HyperOS unless --force-boot-a; fallback slot untouched unless --also-update-boot-b)')
        if args.update_recovery:
            print('  7. Flash 100 MiB recovery-fixed.img to recovery_a (recovery_b untouched)')
        print('DRY-RUN COMPLETE: nothing was written to a device.')
        write_report(args.report, 'complete', ok=True, extra={'update_id': update_id, 'dry_run': True})
        return

    if not args.yes:
        if not sys.stdin.isatty():
            parser.error('pass --yes in non-interactive mode to confirm attended incremental update')
        print(f'About to apply NON-DESTRUCTIVE incremental update {update_id} to tablet {args.serial}.')
        print('GPT, HyperOS userdata, /home and user accounts will NOT be touched.')
        if input('Type YES to continue / 输入 YES 继续: ') != 'YES':
            parser.error('incremental update cancelled')

    helper_script = HERE / 'lib/apply-update-root.sh'
    if not helper_script.is_file():
        raise RuntimeError('missing helper script: ' + str(helper_script))

    scratch = tempfile.TemporaryDirectory(prefix='liuqin-update-')
    server = None
    try:
        stage_dir = Path(scratch.name) / 'serve'
        stage_dir.mkdir()
        shutil.copy2(helper_script, stage_dir / 'apply-update-root.sh')
        for name in manifest['files']:
            shutil.copy2(bundle / name, stage_dir / name)

        padded_boot = None
        if 'boot' in components:
            padded_boot = core.pad_boot_image(
                bundle / components['boot'],
                manifest['files'][components['boot']],
                boot_bytes,
                scratch.name,
            )

        write_report(args.report, 'ram-boot')
        print('Booting RAM maintenance shell for non-destructive incremental update...', flush=True)
        fastboot('boot', str(installer_img))
        deadline = time.monotonic() + 120
        while True:
            try:
                boot_id = core.command(
                    args.device_address,
                    'test "$(cat /etc/liuqin-installer)" = liuqin && cat /proc/sys/kernel/random/boot_id',
                ).decode().strip()
                uuid.UUID(boot_id)
                break
            except (OSError, RuntimeError, ValueError):
                if time.monotonic() >= deadline:
                    raise RuntimeError('USB channel did not become ready; no device storage was modified')
                time.sleep(2)

        def remote(cmd, timeout=180):
            guard = 'test "$(cat /proc/sys/kernel/random/boot_id)" = ' + shlex.quote(boot_id)
            return core.command(args.device_address, guard + ' && ' + cmd, timeout)

        cmdline = shlex.split(remote('cat /proc/cmdline').decode())
        serial = next((i.split('=', 1)[1] for i in cmdline if i.startswith('androidboot.serialno=')), '')
        if serial != args.serial:
            raise RuntimeError('RAM device serial mismatch')

        # Back up boot_a, boot_b, and optionally recovery_a BEFORE any write
        write_report(args.report, 'backup')
        backup.mkdir(parents=True)
        backup_manifest = {'format': 'liuqin-update-backup/1', 'serial': args.serial,
                           'update_id': update_id, 'partitions': {}}
        to_backup = ['boot_a', 'boot_b'] + (['recovery_a'] if args.update_recovery else [])
        for part in to_backup:
            print(f'Backing up {part}...', flush=True)
            data = remote(f'cat /dev/disk/by-partlabel/{part}', timeout=300)
            out_img = backup / f'{part}.img'
            out_img.write_bytes(data)
            backup_manifest['partitions'][part] = {'bytes': len(data), 'sha256': sha256_file(out_img)}
        (backup / 'backup-manifest.json').write_text(
            json.dumps(backup_manifest, indent=2) + '\n', encoding='utf-8')

        # Serve update files over USB HTTP and run apply-update-root.sh on device
        write_report(args.report, 'apply-root')
        server, host_ip, port = start_http_server(stage_dir, args.host_address, args.device_address, args.http_port)
        base_url = f'http://{host_ip}:{port}'
        remote(f'/bin/busybox wget -q -O /tmp/apply-update-root.sh {shlex.quote(base_url + "/apply-update-root.sh")} '
               f'&& chmod +x /tmp/apply-update-root.sh')
        cmd_parts = ['sh', '/tmp/apply-update-root.sh', '--update-id', update_id]
        if manifest.get('kernel_release'):
            cmd_parts += ['--kernel-release', manifest['kernel_release']]
        if 'kernel_modules' in components:
            name = components['kernel_modules']
            cmd_parts += ['--modules-url', f'{base_url}/{name}', '--modules-sha256', manifest['files'][name]]
        if 'rpm_updates' in components:
            name = components['rpm_updates']
            cmd_parts += ['--rpms-url', f'{base_url}/{name}', '--rpms-sha256', manifest['files'][name]]
        if 'rootfs_overlay' in components:
            name = components['rootfs_overlay']
            cmd_parts += ['--overlay-url', f'{base_url}/{name}', '--overlay-sha256', manifest['files'][name]]
        if 'boot' in components:
            name = components['boot']
            cmd_parts += ['--boot-url', f'{base_url}/{name}', '--boot-sha256', manifest['files'][name]]
        out_text = remote(shlex.join(cmd_parts), timeout=600).decode()
        print(out_text, flush=True)
        if 'UPDATE_ROOT_APPLIED' not in out_text:
            raise RuntimeError('device did not confirm UPDATE_ROOT_APPLIED')

        detected_layout = 'linux-only'
        boot_a_ver = 'unknown'
        for line in out_text.splitlines():
            if 'LAYOUT=' in line:
                detected_layout = line.split('LAYOUT=', 1)[1].strip()
            elif 'BOOT_A_HEADER_VERSION=' in line:
                boot_a_ver = line.split('BOOT_A_HEADER_VERSION=', 1)[1].strip()

        # Reboot into Fastboot for partition flashes (boot / recovery)
        flashes = []
        if padded_boot is not None:
            if detected_layout == 'dual-boot':
                if boot_a_ver == '2' or args.force_boot_a:
                    flashes.append(('boot_a', padded_boot[0]))
                else:
                    print(f'NOTE: boot_a currently holds header v{boot_a_ver} (HyperOS); '
                          'leaving boot_a on HyperOS. LIUQIN_BOOT Fedora image is already updated.')
                if args.also_update_boot_b:
                    flashes.append(('boot_b', padded_boot[0]))
            else:
                target_slot = f'boot_{current_slot}'
                flashes.append((target_slot, padded_boot[0]))
                if args.also_update_boot_b:
                    other = 'boot_a' if current_slot == 'b' else 'boot_b'
                    flashes.append((other, padded_boot[0]))

        if args.update_recovery:
            if detected_layout != 'dual-boot':
                print('NOTE: detected linux-only layout; skipping recovery_a flash.')
            else:
                flashes.append(('recovery_a', bundle / components['recovery_fixed']))

        write_report(args.report, 'flash')
        remote('reboot bootloader || /bin/busybox reboot -f', timeout=30)
        time.sleep(5)
        wait_for_fastboot(fastboot, timeout=90)
        for part, img_path in flashes:
            print(f'Flashing {part} <- {img_path.name}...', flush=True)
            fastboot('flash', part, str(img_path))
        fastboot('reboot')
        write_report(args.report, 'complete', ok=True, extra={
            'update_id': update_id, 'layout': detected_layout,
            'flashed': [p for p, _ in flashes], 'backup': str(backup),
        })
        print(f'Incremental update {update_id} complete. Pre-update backups saved in {backup}.')
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        scratch.cleanup()


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as err:
        sys.exit(f'Incremental update stopped: {err}')
