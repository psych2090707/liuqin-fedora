#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Export a firmware-free base, or prepare a PRIVATE local install bundle.

This program never contacts, boots or writes a device.  Python 3.11+ is enough
on Linux and Windows: the password hash uses crypt(3), openssl or a portable
SHA-512 crypt fallback, and zstd inputs use Python's zstd module, the
``zstandard`` package or a zstd executable.  Android v2 layout follows AOSP
system/tools/mkbootimg (write_header/write_data).
Only the reviewed v2/4096/no-second/no-recovery format is accepted.
"""
import argparse
import copy
import getpass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import stat
import struct
import subprocess
import tarfile

MAX_BOOT = 201326592
RECOVERY_PARTITION_BYTES = 104857600
ALLOWED_FIRMWARE = {'regulatory.db', 'regulatory.db.p7s',
                    'qcom/sm8450/Xiaomi-Pad-6-Pro-tplg.bin'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def zstd_decode(path):
    """Decode a .zst input with whatever this host actually has.

    Windows 11 has no zstd executable by default, so prefer Python's own
    support (3.14+) and the pip-installable ``zstandard`` module before
    falling back to the command.  The caller gets one actionable error
    instead of a missing-binary traceback.
    """
    try:
        from compression import zstd  # Python 3.14+
        return zstd.decompress(path.read_bytes())
    except ImportError:
        pass
    try:
        import zstandard
        with path.open('rb') as stream:
            return zstandard.ZstdDecompressor().stream_reader(stream).read()
    except ImportError:
        pass
    executable = shutil.which('zstd')
    if not executable:
        raise ValueError('zstd input needs Python 3.14+, the zstandard module, or a zstd executable: '
                         + str(path) + ' —— 可运行 `python -m pip install zstandard` 后重试')
    return subprocess.run([executable, '-q', '-d', '-c', str(path)],
                          check=True, capture_output=True).stdout


# crypt(3) base64, used only by the pure-Python SHA-512 fallback below.
_CRYPT64 = './0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
_CRYPT_ORDER = (
    (0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4),
    (47, 5, 26), (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51),
    (31, 52, 10), (53, 11, 32), (12, 33, 54), (34, 55, 13), (56, 14, 35),
    (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60), (40, 61, 19),
    (62, 20, 41), (None, None, 63),
)


def _crypt64(value, length):
    result = []
    for shift in range(0, length * 6, 6):
        result.append(_CRYPT64[(value >> shift) & 0x3f])
    return ''.join(result)


def sha512_crypt(password, salt=None):
    """Ulrich Drepper's SHA-512 crypt ($6$), for hosts without crypt(3).

    Used only to write the prepared image's shadow entry; verified against
    the system crypt/openssl in tests.  Salt is the plain 16-character form.
    """
    salt = salt or ''.join(secrets.choice(_CRYPT64) for _ in range(16))
    if not 1 <= len(salt) <= 16 or any(c not in _CRYPT64 for c in salt):
        raise ValueError('invalid SHA-512 crypt salt')
    raw = password.encode()
    salt_bytes = salt.encode()

    def digest(*parts):
        context = hashlib.sha512()
        for part in parts:
            context.update(part)
        return context.digest()

    alternate = digest(raw, salt_bytes, raw)
    context = hashlib.sha512(raw + salt_bytes)
    remaining = len(raw)
    while remaining > 0:
        context.update(alternate[:min(remaining, 64)])
        remaining -= 64
    remaining = len(raw)
    while remaining > 0:
        context.update(alternate if remaining & 1 else raw)
        remaining >>= 1
    alternate = context.digest()

    # Digest P repeats the password `len(password)` times; digest S repeats
    # the salt 16 + A[0] times and keeps the salt-length prefix.  Both rules
    # are the ones glibc and passlib implement.
    p_bytes = digest(raw * len(raw))
    s_bytes = digest(salt_bytes * (16 + alternate[0]))[:len(salt)]
    p = (p_bytes * ((len(raw) + 63) // 64))[:len(raw)]
    s = (s_bytes * ((len(salt) + 63) // 64))[:len(salt)]

    result = alternate
    for index in range(5000):
        context = hashlib.sha512()
        context.update(p if index & 1 else result)
        if index % 3:
            context.update(s)
        if index % 7:
            context.update(p)
        context.update(result if index & 1 else p)
        result = context.digest()

    encoded = ''.join(_crypt64(((0 if a is None else result[a]) << 16) |
                               ((0 if b is None else result[b]) << 8) |
                               result[c], 4 if a is not None else 2)
                      for a, b, c in _CRYPT_ORDER)
    return '$6$' + salt + '$' + encoded


def password_hash(password):
    """SHA-512 crypt via crypt(3), openssl, or the portable fallback."""
    try:
        import crypt
        hashed = crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))
        if hashed and hashed.startswith('$6$'):
            return hashed
    except (ImportError, AttributeError, OSError):
        pass
    executable = shutil.which('openssl')
    if executable:
        # Pass raw UTF-8 bytes so Windows text mode never injects \r into the password.
        result = subprocess.run([executable, 'passwd', '-6', '-stdin'],
                                input=(password + '\n').encode('utf-8'), check=True,
                                capture_output=True).stdout.decode('ascii', errors='strict').strip()
        if result.startswith('$6$'):
            return result
    return sha512_crypt(password)


def read_password_file(path):
    password_file = Path(path)
    if os.name != 'nt' and password_file.stat().st_mode & 0o077:
        raise ValueError('--password-file must not be readable by other users: chmod 600 ' +
                         str(password_file))
    password = password_file.read_text().rstrip('\r\n')
    if '\n' in password or '\r' in password:
        raise ValueError('--password-file must contain one line')
    return password


def safe_name(name):
    name = name.removeprefix('./')
    if name == '.':
        return name
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(p in ('..', '') for p in path.parts):
        raise ValueError('unsafe archive path')
    if '\n' in name or '\r' in name or '\x00' in name:
        raise ValueError('unsafe archive name')
    return str(path)


def boot_parts(data):
    if len(data) > MAX_BOOT or len(data) < 4096 or data[:8] != b'ANDROID!':
        raise ValueError('not a bounded Android boot image')
    value = lambda off: struct.unpack_from('<I', data, off)[0]
    if (value(36), value(40), value(1644), value(24), value(1632)) != (4096, 2, 1660, 0, 0):
        raise ValueError('requires Android v2/4096 without second or recovery payload')
    sizes = (value(8), value(16), value(1648))
    if not all(sizes):
        raise ValueError('empty boot payload')
    offset = 4096
    result = []
    for size in sizes:
        end = offset + size
        aligned = (end + 4095) & ~4095
        if aligned > len(data) or any(data[end:aligned]):
            raise ValueError('truncated payload or nonzero image padding')
        result.append(data[offset:end])
        offset = aligned
    if offset != len(data):
        raise ValueError('unexpected footer or extra payload')
    return bytearray(data[:4096]), *result


def replace_ramdisk(data, ramdisk):
    header, kernel, old_ramdisk, dtb = boot_parts(data)
    struct.pack_into('<I', header, 16, len(ramdisk))
    checksum = hashlib.sha1()
    for payload in (kernel, ramdisk, b'', b'', dtb):
        checksum.update(payload)
        checksum.update(struct.pack('<I', len(payload)))
    header[576:608] = checksum.digest().ljust(32, b'\0')
    result = bytes(header)
    for payload in (kernel, ramdisk, dtb):
        result += payload + b'\0' * (-len(payload) % 4096)
    boot_parts(result)
    return result


def build_fixed_recovery_image(recovery_ram_bytes, dtbo_raw, out_path, avb_key_path=None, rollback_index=1):
    """Assemble a 100 MiB Boot v2 fixed recovery_a image with embedded DTBO + RSA2048 AVB footer."""
    if len(dtbo_raw) < 32 or struct.unpack_from('>I', dtbo_raw, 0)[0] != 0xD7B7AB1E:
        raise ValueError('invalid stock dtbo.img (missing DTBO table magic 0xd7b7ab1e)')
    dtbo_size = struct.unpack_from('>I', dtbo_raw, 4)[0]
    if dtbo_size < 32 or dtbo_size > len(dtbo_raw):
        raise ValueError(f'invalid DTBO total_size ({dtbo_size}) in stock dtbo.img')
    dtbo_trimmed = dtbo_raw[:dtbo_size]

    avbtool = shutil.which('avbtool')
    openssl = shutil.which('openssl')
    if not avbtool or not openssl:
        raise ValueError(
            'dual-boot fixed recovery assembly requires avbtool and openssl on PATH '
            '—— 封装固定双系统 Recovery 需要本机安装 avbtool 与 openssl')

    header, kernel, ramdisk, dtb = boot_parts(recovery_ram_bytes)
    # Mark fixed_installer_version=1 in /etc/liuqin-native-recovery.json inside ramdisk
    entries = read_cpio(ramdisk)
    meta_key = 'etc/liuqin-native-recovery.json'
    if meta_key in entries:
        fields, payload = entries[meta_key]
        meta = json.loads(payload.decode('utf-8'))
        meta['fixed_installer_version'] = 1
        entries[meta_key] = (fields, (json.dumps(meta, indent=2) + '\n').encode('utf-8'))
        ramdisk = write_cpio(entries)

    def align4096(n):
        return (n + 4095) & ~4095

    dtbo_offset = 4096 + align4096(len(kernel)) + align4096(len(ramdisk))
    struct.pack_into('<I', header, 16, len(ramdisk))
    struct.pack_into('<I', header, 1632, len(dtbo_trimmed))
    struct.pack_into('<Q', header, 1636, dtbo_offset)
    checksum = hashlib.sha1()
    for payload in (kernel, ramdisk, b'', dtbo_trimmed, dtb):
        checksum.update(payload)
        checksum.update(struct.pack('<I', len(payload)))
    header[576:608] = checksum.digest().ljust(32, b'\0')

    raw_img = bytearray(header)
    for payload in (kernel, ramdisk, dtbo_trimmed, dtb):
        raw_img.extend(payload)
        raw_img.extend(b'\0' * (-len(payload) % 4096))
    if len(raw_img) > RECOVERY_PARTITION_BYTES - 128 * 1024:
        raise ValueError(f'fixed recovery payload ({len(raw_img)} B) exceeds 100 MiB partition budget')

    import tempfile as _tempfile
    with _tempfile.TemporaryDirectory(prefix='liuqin-rec-avb-') as td:
        stage_img = Path(td) / 'recovery.img'
        stage_img.write_bytes(raw_img)
        salt = digest(bytes(raw_img))
        if avb_key_path is not None:
            key = Path(avb_key_path).expanduser().resolve()
            if not key.is_file():
                key.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run([openssl, 'genrsa', '-out', str(key), '2048'],
                               check=True, capture_output=True)
                key.chmod(0o600)
        else:
            key = Path(td) / 'recovery-avb-rsa2048.pem'
            subprocess.run([openssl, 'genrsa', '-out', str(key), '2048'],
                           check=True, capture_output=True)
            key.chmod(0o600)

        subprocess.run([
            avbtool, 'add_hash_footer',
            '--image', str(stage_img),
            '--partition_name', 'recovery',
            '--partition_size', str(RECOVERY_PARTITION_BYTES),
            '--algorithm', 'SHA256_RSA2048',
            '--key', str(key),
            '--salt', salt,
            '--rollback_index', str(rollback_index),
        ], check=True, capture_output=True)
        subprocess.run([avbtool, 'verify_image', '--image', str(stage_img), '--key', str(key)],
                       check=True, capture_output=True)
        shutil.copyfile(stage_img, out_path)
    if out_path.stat().st_size != RECOVERY_PARTITION_BYTES:
        raise ValueError('fixed recovery image is not 100 MiB after AVB footer')


def load_stock_dual_inputs(stock_rom=None, recovery_dtbo=None, android_boot=None):
    """Load stock dtbo.img and boot.img from a Fastboot ROM dir/.tgz or explicit files."""
    dtbo_bytes = None
    boot_bytes = None
    if stock_rom is not None:
        src = Path(stock_rom).expanduser().resolve()
        if src.is_dir():
            for cand in (src / 'images/dtbo.img', src / 'dtbo.img'):
                if cand.is_file():
                    dtbo_bytes = cand.read_bytes()
                    break
            for cand in (src / 'images/boot.img', src / 'boot.img'):
                if cand.is_file():
                    boot_bytes = cand.read_bytes()
                    break
            if dtbo_bytes is None or boot_bytes is None:
                # Also search one nested ROM directory inside extracted folder
                for sub in sorted(src.iterdir()):
                    if sub.is_dir():
                        if dtbo_bytes is None and (sub / 'images/dtbo.img').is_file():
                            dtbo_bytes = (sub / 'images/dtbo.img').read_bytes()
                        if boot_bytes is None and (sub / 'images/boot.img').is_file():
                            boot_bytes = (sub / 'images/boot.img').read_bytes()
        elif src.is_file():
            with tarfile.open(src, 'r:*') as tf:
                for member in tf:
                    if not member.isfile():
                        continue
                    base = PurePosixPath(member.name).name
                    parent = PurePosixPath(member.name).parent.name
                    if base == 'dtbo.img' and parent == 'images' and dtbo_bytes is None:
                        dtbo_bytes = tf.extractfile(member).read()
                    elif base == 'boot.img' and parent == 'images' and boot_bytes is None:
                        boot_bytes = tf.extractfile(member).read()
                    if dtbo_bytes is not None and boot_bytes is not None:
                        break
        else:
            raise ValueError('--stock-rom path not found: ' + str(src))
    if recovery_dtbo is not None:
        dtbo_bytes = Path(recovery_dtbo).expanduser().resolve().read_bytes()
    if android_boot is not None:
        boot_bytes = Path(android_boot).expanduser().resolve().read_bytes()
    if dtbo_bytes is None or boot_bytes is None:
        raise ValueError('dual-boot preparation requires both dtbo.img and Android boot.img '
                         '(pass --stock-rom <ROM dir or .tgz>, or both --recovery-dtbo and --android-boot)')
    if len(boot_bytes) < 4096 or boot_bytes[:8] != b'ANDROID!' or len(boot_bytes) > MAX_BOOT:
        raise ValueError('supplied Android boot.img is not a valid bounded Android boot image')
    return dtbo_bytes, boot_bytes


def load_stock_dtbo(stock_rom=None, recovery_dtbo=None):
    """Load stock dtbo.img alone (for incremental Recovery updates without re-provisioning Android)."""
    if recovery_dtbo is not None:
        return Path(recovery_dtbo).expanduser().resolve().read_bytes()
    if stock_rom is None:
        raise ValueError('updating recovery_a requires --stock-rom or --recovery-dtbo')
    src = Path(stock_rom).expanduser().resolve()
    dtbo_bytes = None
    if src.is_dir():
        for cand in (src / 'images/dtbo.img', src / 'dtbo.img'):
            if cand.is_file():
                dtbo_bytes = cand.read_bytes()
                break
        if dtbo_bytes is None:
            for sub in sorted(src.iterdir()):
                if sub.is_dir() and (sub / 'images/dtbo.img').is_file():
                    dtbo_bytes = (sub / 'images/dtbo.img').read_bytes()
                    break
    elif src.is_file():
        with tarfile.open(src, 'r:*') as tf:
            for member in tf:
                if not member.isfile():
                    continue
                if PurePosixPath(member.name).name == 'dtbo.img' and PurePosixPath(member.name).parent.name == 'images':
                    dtbo_bytes = tf.extractfile(member).read()
                    break
    else:
        raise ValueError('--stock-rom path not found: ' + str(src))
    if dtbo_bytes is None:
        raise ValueError('dtbo.img not found in --stock-rom: ' + str(src))
    return dtbo_bytes


def read_cpio(compressed):
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        data = stream.read(512 * 1024 * 1024 + 1)
    if len(data) > 512 * 1024 * 1024:
        raise ValueError('ramdisk decompression limit exceeded')
    result = {}
    offset = 0
    while offset + 110 <= len(data):
        if data[offset:offset + 6] != b'070701':
            raise ValueError('expected newc cpio')
        fields = [int(data[offset + 6 + i * 8:offset + 14 + i * 8], 16) for i in range(13)]
        size, namesize = fields[6], fields[11]
        if not 1 <= namesize <= 4096 or offset + 110 + namesize > len(data):
            raise ValueError('invalid cpio name')
        rawname = data[offset + 110:offset + 110 + namesize]
        if rawname[-1:] != b'\0':
            raise ValueError('unterminated cpio name')
        name = rawname[:-1].decode()
        offset = (offset + 110 + namesize + 3) & ~3
        if name == 'TRAILER!!!':
            if size or any(data[offset:]):
                raise ValueError('unexpected cpio trailer content')
            return result
        name = safe_name(name)
        if name in result or offset + size > len(data):
            raise ValueError('duplicate or truncated cpio member')
        result[name] = (fields, data[offset:offset + size])
        offset = (offset + size + 3) & ~3
    raise ValueError('missing cpio trailer')


def write_cpio(entries):
    result = bytearray()
    trailer = ([0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 11, 0], b'')
    for name, (fields, payload) in [*entries.items(), ('TRAILER!!!', trailer)]:
        fields = list(fields)
        rawname = name.encode() + b'\0'
        fields[6], fields[11] = len(payload), len(rawname)
        result.extend(b'070701' + ''.join(f'{v:08x}' for v in fields).encode() + rawname)
        result.extend(b'\0' * (-len(result) % 4))
        result.extend(payload)
        result.extend(b'\0' * (-len(result) % 4))
    result.extend(b'\0' * (-len(result) % 512))
    return gzip.compress(result, compresslevel=6, mtime=0)


def firmware_catalog(root, manifest):
    catalog = {}
    for line in manifest.read_text().splitlines():
        expected, name = line.split(None, 1)
        rel = name.removeprefix('/usr/lib/firmware/')
        if rel in ALLOWED_FIRMWARE:
            continue
        path = root / safe_name(rel)
        path.resolve(strict=True).relative_to(root.resolve())
        data = path.read_bytes()
        if digest(data) != expected:
            raise ValueError('firmware source does not match its pinned manifest: ' + rel)
        record = {'source': rel, 'source_sha256': expected, 'decode': None}
        catalog.setdefault(expected, record)
        if rel.endswith('.zst'):
            decoded = zstd_decode(path)
            catalog.setdefault(digest(decoded), dict(record, decode='zstd'))
    return catalog


def tar_metadata(member):
    result = member.get_info()
    result['type'] = member.type.decode('ascii')
    result['pax_headers'] = dict(member.pax_headers)
    return result


def tar_member(record):
    member = tarfile.TarInfo(record['name'])
    for key in ('mode', 'uid', 'gid', 'size', 'mtime', 'linkname', 'uname', 'gname', 'devmajor', 'devminor'):
        setattr(member, key, record[key])
    member.type = record['type'].encode('ascii')
    member.pax_headers = dict(record['pax_headers'])
    return member


def rewrite_tar(source, target, transform, additions=()):
    with tarfile.open(source, 'r|gz') as incoming, target.open('xb') as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=1, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode='w|', format=tarfile.PAX_FORMAT) as outgoing:
                seen = set()
                for member in incoming:
                    name = safe_name(member.name)
                    if name in seen:
                        raise ValueError('duplicate rootfs archive member: ' + name)
                    seen.add(name)
                    if member.size > 512 * 1024 * 1024:
                        raise ValueError('unexpectedly large rootfs member')
                    data = incoming.extractfile(member).read() if member.isreg() else b''
                    new = transform(member, data)
                    if new is not None:
                        item, payload = new
                        item = copy.copy(item)
                        item.pax_headers = dict(item.pax_headers)
                        if item.isreg():
                            item.size = len(payload)
                        outgoing.addfile(item, io.BytesIO(payload) if item.isreg() else None)
                for member, payload in additions:
                    name = safe_name(member.name)
                    if name in seen:
                        raise ValueError('addition conflicts with a rootfs member')
                    seen.add(name)
                    outgoing.addfile(member, io.BytesIO(payload) if member.isreg() else None)


def new_directory(path):
    if path.exists() or path.is_symlink():
        raise ValueError('output already exists; choose a new directory')
    path.mkdir(parents=True)


def write_checksums(root):
    files = sorted(p for p in root.iterdir() if p.is_file() and p.name != 'SHA256SUMS')
    (root / 'SHA256SUMS').write_text(''.join(f'{file_digest(p)}  {p.name}\n' for p in files))


def export_base(args):
    bundle = args.bundle.resolve(strict=True)
    private = json.loads((bundle / 'bundle.json').read_text())
    provenance = json.loads((args.root / 'usr/share/liuqin/firmware-provenance.json').read_text())
    if private['device'] != 'liuqin' or not provenance['files']:
        raise ValueError('expected a complete private liuqin assembly with firmware provenance')
    catalog = firmware_catalog(args.firmware, args.firmware_manifest)
    stock_audio = getattr(args, 'stock_audio', None)
    stock_audio_source = None
    if stock_audio:
        stock_audio_source = json.loads((Path(__file__).resolve().parents[2] /
                                        'packaging/release/stock-audio.json').read_text())
        for name, expected in stock_audio_source['files'].items():
            path = stock_audio / name
            if file_digest(path) != expected:
                raise ValueError('stock audio firmware checksum mismatch: ' + name)
            catalog[expected] = {'source': 'stock-audio/' + name,
                                 'source_sha256': expected, 'decode': None,
                                 'origin': 'stock-audio'}
    root_paths = {r['path'].lstrip('/'): r for r in provenance['files']}
    recovery_ram = getattr(args, 'recovery_ram', None)
    dual_boot_status = ('Route 3 native touch Recovery supported via local stock ROM preparation'
                        if recovery_ram else 'not verified; not supported')
    result = {'format': 'liuqin-public-base/1', 'device': 'liuqin', 'release': '45',
              'desktop': 'gnome', 'desktop_user': args.user,
              'kernel_release': private['kernel_release'], 'kernel_build_id': args.kernel_build_id,
              'requires_local_preparation': True, 'device_ready': False,
              'fresh_install_verified': False, 'dual_boot': dual_boot_status,
              'firmware_source': {'repository': 'https://github.com/yzddmr6/xiaomipad-6pro-mainline',
                                  'commit': 'f5a535f5c1c980f042b58cb77467ff8f02a5518e',
                                  'subdirectory': 'device/firmware/usr/lib/firmware'},
              'rootfs_restore': [], 'ramdisk_restore': {}, 'files': {}}
    if stock_audio_source:
        result['stock_audio_source'] = stock_audio_source
    new_directory(args.out)
    boot_inputs = [(fn, bundle / fn, private['files'][fn]) for fn in ('boot.img', 'installer.img')]
    if recovery_ram:
        rec_path = Path(recovery_ram).expanduser().resolve(strict=True)
        boot_inputs.append(('recovery-ram.img', rec_path, file_digest(rec_path)))
    for filename, src_path, expected_sha in boot_inputs:
        data = src_path.read_bytes()
        if digest(data) != expected_sha:
            raise ValueError('private boot payload changed: ' + filename)
        _, _, ramdisk, _ = boot_parts(data)
        if replace_ramdisk(data, ramdisk) != data:
            raise ValueError('Android header identity roundtrip failed')
        entries = read_cpio(ramdisk)
        removed = []
        for name, (fields, payload) in list(entries.items()):
            recipe = catalog.get(digest(payload)) if stat.S_ISREG(fields[1]) else None
            if recipe:
                removed.append(dict(recipe, name=name, fields=fields, sha256=digest(payload)))
                del entries[name]
        if not removed:
            raise ValueError('expected vendor firmware in each private ramdisk: ' + filename)
        result['ramdisk_restore'][filename] = removed
        template = filename.replace('.img', '.base.img')
        (args.out / template).write_bytes(replace_ramdisk(data, write_cpio(entries)))
        result['files'][template] = file_digest(args.out / template)

    def strip(member, data):
        name = safe_name(member.name)
        if name.startswith('usr/lib/firmware/cirrus/cs35l41-dsp1-spk-prot-10251826-') and \
                name.rsplit('/', 1)[-1].split('-')[-1] in {
                    channel + '.' + suffix for channel in ('tl', 'tr', 'bl', 'br')
                    for suffix in ('bin', 'wmfw')} and not stock_audio_source:
            raise ValueError('private stock speaker tuning found; export requires --stock-audio')
        original = root_paths.get(name)
        recipe = catalog.get(digest(data)) if member.isreg() else None
        if original or recipe:
            if member.issym():
                if not original or member.linkname != original.get('symlink_target'):
                    raise ValueError('unrecognized firmware symlink')
                recipe = {'source': original['source_path'].removeprefix('/usr/lib/firmware/'),
                          'source_sha256': original['source_sha256'], 'decode': None}
            elif not member.isreg() or recipe is None:
                raise ValueError('unknown firmware metadata or content: ' + name)
            result['rootfs_restore'].append(dict(recipe, tar=tar_metadata(member), sha256=digest(data)))
            return None
        return member, data

    rewrite_tar(bundle / 'rootfs.tar.gz', args.out / 'rootfs.base.tar.gz', strip)
    removed_names = {safe_name(r['tar']['name']) for r in result['rootfs_restore']}
    if not set(root_paths) <= removed_names:
        raise ValueError('some private firmware paths were not removed')
    if stock_audio_source:
        expected_audio = {
            'usr/lib/firmware/cirrus/cs35l41-dsp1-spk-prot-10251826-' + channel + '.' + suffix
            for channel in ('tl', 'tr', 'bl', 'br') for suffix in ('bin', 'wmfw')}
        actual_audio = {safe_name(r['tar']['name']) for r in result['rootfs_restore']
                        if r.get('origin') == 'stock-audio'}
        if actual_audio != expected_audio:
            raise ValueError('expected all eight stock speaker files in the private rootfs')
    result['files']['rootfs.base.tar.gz'] = file_digest(args.out / 'rootfs.base.tar.gz')
    (args.out / 'image.json').write_text(json.dumps(result, indent=2) + '\n')
    write_checksums(args.out)
    print('Exported public base; vendor payloads removed from rootfs and both boot images')


def load_verified(base):
    manifest = json.loads((base / 'image.json').read_text())
    if manifest['format'] != 'liuqin-public-base/1' or manifest['device'] != 'liuqin':
        raise ValueError('unsupported public image manifest')
    for name, expected in manifest['files'].items():
        if '/' in name or name in ('', '.', '..') or file_digest(base / name) != expected:
            raise ValueError('base image checksum mismatch: ' + name)
    return manifest


def local_payload(root, recipe):
    path = root / safe_name(recipe['source'])
    path.resolve(strict=True).relative_to(root.resolve())
    data = path.read_bytes()
    if digest(data) != recipe['source_sha256']:
        raise ValueError('wrong or changed firmware input: ' + recipe['source'])
    if recipe['decode'] == 'zstd':
        data = zstd_decode(path)
    elif recipe['decode'] is not None:
        raise ValueError('unknown firmware encoding')
    if 'sha256' in recipe and digest(data) != recipe['sha256']:
        # Symlink archive records have no data; their source digest is checked
        # above and their original link text is restored below.
        if recipe.get('tar', {}).get('type') != tarfile.SYMTYPE.decode():
            raise ValueError('decoded firmware checksum mismatch')
    return data


def _load_overlay_members(path):
    """Read validated incremental rootfs-overlay.tar.gz into {safe_name: (TarInfo, bytes)}."""
    entries = {}
    with tarfile.open(path, 'r:*') as tf:
        for member in tf:
            name = safe_name(member.name)
            if not name:
                continue
            if name in FORBIDDEN_OVERLAY_EXACT or name.startswith(FORBIDDEN_OVERLAY_PREFIXES):
                raise ValueError('incremental overlay must not modify protected path: ' + name)
            data = tf.extractfile(member).read() if member.isreg() else b''
            item = copy.copy(member)
            item.name = './' + name
            item.pax_headers = dict(member.pax_headers)
            entries[name] = (item, data)
    return entries


def prepare(args):
    manifest = load_verified(args.base)
    update_base = getattr(args, 'update_base', None)
    update_manifest = None
    overlay_members = {}
    if update_base is not None:
        update_base = Path(update_base).expanduser().resolve(strict=True)
        update_manifest = load_verified_update(update_base)
        upd_krel = update_manifest.get('kernel_release')
        if upd_krel and upd_krel != manifest.get('kernel_release'):
            raise ValueError(
                f'update-base kernel_release ({upd_krel}) does not match base ({manifest.get("kernel_release")}); '
                'overlaying a different kernel onto a full base requires a matching release')
        if 'rootfs_overlay' in update_manifest.get('components', {}):
            overlay_members = _load_overlay_members(
                update_base / update_manifest['components']['rootfs_overlay'])

    # Resolve ramdisk templates and firmware recipes: update-base overrides matching
    # boot/installer/recovery-ram templates from the base image.
    ramdisk_sources = {}
    for filename, records in manifest['ramdisk_restore'].items():
        ramdisk_sources[filename] = (args.base / filename.replace('.img', '.base.img'), records)
    if update_manifest is not None:
        upd_comps = update_manifest.get('components', {})
        upd_ramdisks = update_manifest.get('ramdisk_restore', {})
        for comp_key, filename in (
            ('boot', 'boot.img'),
            ('installer', 'installer.img'),
            ('recovery_ram', 'recovery-ram.img'),
        ):
            if comp_key in upd_comps:
                ramdisk_sources[filename] = (
                    update_base / upd_comps[comp_key],
                    upd_ramdisks.get(filename, []),
                )

    recipes = list(manifest['rootfs_restore'])
    for _, records in ramdisk_sources.values():
        recipes.extend(records)
    payloads = {}
    for recipe in recipes:
        key = (recipe['source'], recipe['decode'])
        payloads[key] = local_payload(args.firmware, recipe)
    if update_manifest is not None:
        print(f'Base, incremental patch {update_manifest["update_id"]}, and all required local firmware verified. '
              'Nothing has been written to a device.')
    else:
        print('Base and all required local firmware verified. Nothing has been written to a device.')
    if args.check:
        return
    password_file = getattr(args, 'password_file', None)
    if password_file:
        password = read_password_file(password_file)
        if len(password) < 8:
            raise ValueError('the password must have at least 8 characters')
    else:
        password = getpass.getpass('Choose a NEW password for the tablet user: ')
        if len(password) < 8 or password != getpass.getpass('Repeat the password: '):
            raise ValueError('passwords must match and have at least 8 characters')
    hashed = password_hash(password)
    if not hashed.startswith('$6$'):
        raise ValueError('could not produce a SHA-512 password hash')
    password = None
    new_directory(args.out)
    args.out.chmod(0o700)
    for filename, (template_path, records) in ramdisk_sources.items():
        data = template_path.read_bytes()
        entries = read_cpio(boot_parts(data)[2])
        for record in records:
            if record['name'] in entries:
                raise ValueError('firmware conflicts with a base ramdisk path')
            entries[record['name']] = (record['fields'], payloads[(record['source'], record['decode'])])
        (args.out / filename).write_bytes(replace_ramdisk(data, write_cpio(entries)))
    found_shadow = False
    replaced_overlay = set()

    def personalize(member, data):
        nonlocal found_shadow
        name = safe_name(member.name)
        if name == 'etc/shadow':
            lines = []
            for line in data.decode().splitlines():
                fields = line.split(':')
                if fields[0] == manifest['desktop_user']:
                    fields[1] = hashed
                    found_shadow = True
                lines.append(':'.join(fields))
            return member, ('\n'.join(lines) + '\n').encode()
        if name == 'usr/share/liuqin/public-image.json':
            config = json.loads(data)
            config['requires_local_preparation'] = False
            config['user_password'] = 'set privately by the recipient'
            if update_manifest is not None:
                config['update_applied'] = update_manifest['update_id']
            return member, (json.dumps(config, indent=2) + '\n').encode()
        if name in overlay_members:
            ov_item, ov_data = overlay_members[name]
            replaced_overlay.add(name)
            if ov_item.isdir() and member.isdir():
                return member, data
            merged = copy.copy(ov_item)
            merged.pax_headers = dict(ov_item.pax_headers)
            if 'SCHILY.xattr.security.selinux' not in merged.pax_headers and 'SCHILY.xattr.security.selinux' in member.pax_headers:
                merged.pax_headers['SCHILY.xattr.security.selinux'] = member.pax_headers['SCHILY.xattr.security.selinux']
            return merged, ov_data
        return member, data

    additions = []
    for record in manifest['rootfs_restore']:
        member = tar_member(record['tar'])
        payload = payloads[(record['source'], record['decode'])] if member.isreg() else b''
        additions.append((member, payload))
    # Append overlay entries that did not exist in the base rootfs yet (sorted so parents precede children).
    extra_overlay_names = sorted(n for n in overlay_members if n not in replaced_overlay)
    if extra_overlay_names:
        # We only know which overlay names were NOT already in base after streaming base;
        # wrap rewrite_tar by computing additions dynamically or pre-filtering inside transform.
        pass
    def _rewrite_with_overlay():
        with tarfile.open(args.base / 'rootfs.base.tar.gz', 'r|gz') as incoming, (args.out / 'rootfs.tar.gz').open('xb') as raw:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=1, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode='w|', format=tarfile.PAX_FORMAT) as outgoing:
                    seen = set()
                    for member in incoming:
                        name = safe_name(member.name)
                        if name in seen:
                            raise ValueError('duplicate rootfs archive member: ' + name)
                        seen.add(name)
                        if member.size > 512 * 1024 * 1024:
                            raise ValueError('unexpectedly large rootfs member')
                        data = incoming.extractfile(member).read() if member.isreg() else b''
                        new = personalize(member, data)
                        if new is not None:
                            item, payload = new
                            item = copy.copy(item)
                            item.pax_headers = dict(item.pax_headers)
                            if item.isreg():
                                item.size = len(payload)
                            outgoing.addfile(item, io.BytesIO(payload) if item.isreg() else None)
                    for member, payload in additions:
                        name = safe_name(member.name)
                        if name in seen:
                            raise ValueError('addition conflicts with a rootfs member')
                        seen.add(name)
                        outgoing.addfile(member, io.BytesIO(payload) if member.isreg() else None)
                    for name in sorted(overlay_members):
                        if name in seen:
                            continue
                        ov_item, ov_data = overlay_members[name]
                        seen.add(name)
                        item = copy.copy(ov_item)
                        item.pax_headers = dict(ov_item.pax_headers)
                        if item.isreg():
                            item.size = len(ov_data)
                        outgoing.addfile(item, io.BytesIO(ov_data) if item.isreg() else None)
    _rewrite_with_overlay()
    if not found_shadow:
        raise ValueError('desktop user was not found in the image shadow file')
    files = {n: file_digest(args.out / n) for n in ('boot.img', 'installer.img', 'rootfs.tar.gz')}
    supported_layouts = ['linux-only']
    dual_boot_meta = None
    if 'recovery-ram.img' in ramdisk_sources:
        files['recovery-ram.img'] = file_digest(args.out / 'recovery-ram.img')
    stock_rom = getattr(args, 'stock_rom', None)
    recovery_dtbo = getattr(args, 'recovery_dtbo', None)
    android_boot = getattr(args, 'android_boot', None)
    if stock_rom is not None or recovery_dtbo is not None or android_boot is not None:
        if 'recovery-ram.img' not in ramdisk_sources:
            raise ValueError('this public base image does not include recovery-ram.base.img for dual-boot')
        dtbo_raw, android_boot_raw = load_stock_dual_inputs(stock_rom, recovery_dtbo, android_boot)
        (args.out / 'android-boot.img').write_bytes(android_boot_raw)
        build_fixed_recovery_image(
            (args.out / 'recovery-ram.img').read_bytes(),
            dtbo_raw,
            args.out / 'recovery-fixed.img',
            avb_key_path=getattr(args, 'avb_key', None),
            rollback_index=1,
        )
        files['android-boot.img'] = file_digest(args.out / 'android-boot.img')
        files['recovery-fixed.img'] = file_digest(args.out / 'recovery-fixed.img')
        supported_layouts.append('dual-boot')
        dual_boot_meta = {
            'route': 3,
            'recovery_partition': 'recovery_a',
            'recovery_bytes': RECOVERY_PARTITION_BYTES,
            'android_boot_sha256': files['android-boot.img'],
            'recovery_fixed_sha256': files['recovery-fixed.img'],
        }
    layout_note = ('unverified fresh installation; linux-only and Route 3 dual-boot prepared'
                   if 'dual-boot' in supported_layouts
                   else 'unverified fresh installation; linux-only experimental')
    bundle = {'format': 'liuqin-bundle/1', 'device': 'liuqin', 'name': args.out.name,
              'status': 'OFFLINE_BUILT',
              'kernel_release': manifest['kernel_release'], 'device_ready': False,
              'tested_storage_layout': layout_note,
              'offline_only': True, 'project_dirty': False, 'files': files,
              'supported_layouts': supported_layouts,
              'file_bytes': {n: (args.out / n).stat().st_size for n in files},
              'fedora': {'release': '45', 'contract': '/etc/liuqin-fedora-root.contract'},
              'redistribution': 'private-local-only: user-supplied vendor firmware and personal password hash',
              'requires_local_preparation': False}
    if update_manifest is not None:
        bundle['update_applied'] = update_manifest['update_id']
    if dual_boot_meta is not None:
        bundle['dual_boot'] = dual_boot_meta
    (args.out / 'bundle.json').write_text(json.dumps(bundle, indent=2) + '\n')
    write_checksums(args.out)
    if 'dual-boot' in supported_layouts:
        print('PRIVATE local install bundle prepared (linux-only + dual-boot). Do not upload or share it.')
    else:
        print('PRIVATE local install bundle prepared. Do not upload this directory or share it.')


FORBIDDEN_OVERLAY_EXACT = frozenset({
    'home', 'etc/shadow', 'etc/shadow-', 'etc/gshadow', 'etc/gshadow-',
    'etc/passwd', 'etc/passwd-', 'etc/group', 'etc/group-', 'etc/fstab',
    'etc/machine-id', 'etc/liuqin-slpi-disabled',
    'var/lib/liuqin-private', 'var/lib/liuqin-sensors',
})
FORBIDDEN_OVERLAY_PREFIXES = (
    'home/', 'var/lib/liuqin-private/', 'var/lib/liuqin-sensors/',
)


def _strip_boot_ramdisk(src_path, filename, catalog):
    data = Path(src_path).read_bytes()
    _, _, ramdisk, _ = boot_parts(data)
    if replace_ramdisk(data, ramdisk) != data:
        raise ValueError('Android header identity roundtrip failed: ' + filename)
    entries = read_cpio(ramdisk)
    removed = []
    for name, (fields, payload) in list(entries.items()):
        recipe = catalog.get(digest(payload)) if stat.S_ISREG(fields[1]) else None
        if recipe:
            removed.append(dict(recipe, name=name, fields=fields, sha256=digest(payload)))
            del entries[name]
    if not removed:
        raise ValueError('expected vendor firmware in private ramdisk: ' + filename)
    return replace_ramdisk(data, write_cpio(entries)), removed


def validate_modules_archive(path, kernel_release):
    if not kernel_release or '/' in kernel_release or '..' in kernel_release:
        raise ValueError('invalid kernel_release for modules archive: ' + str(kernel_release))
    allowed_parents = {'usr', 'usr/lib', 'usr/lib/modules', f'usr/lib/modules/{kernel_release}'}
    prefix = f'usr/lib/modules/{kernel_release}/'
    file_count = 0
    with tarfile.open(path, 'r:*') as tf:
        for member in tf:
            name = safe_name(member.name)
            if not name:
                continue
            if name in allowed_parents:
                if not member.isdir():
                    raise ValueError('expected directory in modules archive: ' + name)
                continue
            if not name.startswith(prefix):
                raise ValueError('modules archive escapes usr/lib/modules/' + kernel_release + ': ' + name)
            if member.isreg() or member.issym():
                file_count += 1
    if file_count == 0:
        raise ValueError('modules archive contains no files under ' + prefix)
    return file_count


def validate_overlay_archive(path):
    file_count = 0
    with tarfile.open(path, 'r:*') as tf:
        for member in tf:
            name = safe_name(member.name)
            if not name:
                continue
            if name in FORBIDDEN_OVERLAY_EXACT or name.startswith(FORBIDDEN_OVERLAY_PREFIXES):
                raise ValueError('incremental overlay must not modify protected user/device path: ' + name)
            if member.isreg() or member.issym():
                file_count += 1
    if file_count == 0:
        raise ValueError('overlay archive contains no files')
    return file_count


RPM_MAGIC = b'\xed\xab\xee\xdb'


def validate_rpm_updates_archive(path):
    names = []
    with tarfile.open(path, 'r:*') as tf:
        for member in tf:
            name = safe_name(member.name)
            if not name:
                continue
            if member.isdir():
                if name != 'rpms':
                    raise ValueError('unexpected directory in rpm-updates archive: ' + name)
                continue
            if not member.isreg():
                raise ValueError('rpm-updates archive must contain only regular .rpm files: ' + name)
            parts = name.split('/')
            if len(parts) > 2 or (len(parts) == 2 and parts[0] != 'rpms'):
                raise ValueError('unexpected path in rpm-updates archive: ' + name)
            base = parts[-1]
            if not base.endswith('.rpm'):
                raise ValueError('non-RPM file in rpm-updates archive: ' + name)
            if base.lower().startswith('liuqin-firmware'):
                raise ValueError('public incremental rpm-updates must never contain liuqin-firmware: ' + base)
            fh = tf.extractfile(member)
            magic = fh.read(4) if fh is not None else b''
            if magic != RPM_MAGIC:
                raise ValueError('invalid RPM header magic in rpm-updates archive: ' + name)
            names.append(base)
    if not names:
        raise ValueError('rpm-updates archive contains no .rpm packages')
    return sorted(names)


def pack_rpm_dir(rpm_dir, out_archive):
    rpms = sorted(p for p in rpm_dir.iterdir() if p.is_file() and p.name.endswith('.rpm'))
    if not rpms:
        raise ValueError('no .rpm files found in ' + str(rpm_dir))
    with gzip.GzipFile(out_archive, 'wb', compresslevel=6, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode='w') as tf:
            for rpm in rpms:
                ti = tarfile.TarInfo(f'rpms/{rpm.name}')
                data = rpm.read_bytes()
                ti.size = len(data)
                ti.mode = 0o644
                ti.mtime = 0
                ti.uid = 0
                ti.gid = 0
                ti.uname = 'root'
                ti.gname = 'root'
                tf.addfile(ti, io.BytesIO(data))


def export_update(args):
    import re as _re
    if not _re.fullmatch(r'[A-Za-z0-9._-]+', args.update_id):
        raise ValueError('invalid --update-id: ' + args.update_id)
    has_boot = args.boot is not None
    has_installer = args.installer is not None
    has_recovery = args.recovery_ram is not None
    has_modules = args.modules is not None
    has_overlay = args.overlay is not None
    has_rpms = args.rpms is not None
    if not any((has_boot, has_recovery, has_overlay, has_rpms)):
        raise ValueError('export-update needs at least one of --boot, --recovery-ram, --overlay or --rpms')
    if has_boot and not has_modules:
        raise ValueError('export-update with --boot requires paired --modules (kernel-modules.tar.gz)')
    if (has_boot or has_modules) and (not args.kernel_release or not args.kernel_build_id):
        raise ValueError('export-update with --boot/--modules requires --kernel-release and --kernel-build-id')

    catalog = None
    if has_boot or has_installer or has_recovery:
        if not args.firmware or not args.firmware_manifest:
            raise ValueError('export-update with boot/installer/recovery requires --firmware and --firmware-manifest')
        catalog = firmware_catalog(args.firmware, args.firmware_manifest)

    new_directory(args.out)
    components = {}
    ramdisk_restore = {}
    files = {}
    rpm_packages = []

    for comp_key, filename, src_path in (
        ('boot', 'boot.img', args.boot),
        ('installer', 'installer.img', args.installer),
        ('recovery_ram', 'recovery-ram.img', args.recovery_ram),
    ):
        if src_path is None:
            continue
        stripped, removed = _strip_boot_ramdisk(src_path.expanduser().resolve(strict=True), filename, catalog)
        template = filename.replace('.img', '.base.img')
        (args.out / template).write_bytes(stripped)
        components[comp_key] = template
        ramdisk_restore[filename] = removed
        files[template] = file_digest(args.out / template)

    if has_modules:
        src_mod = args.modules.expanduser().resolve(strict=True)
        validate_modules_archive(src_mod, args.kernel_release)
        dst_mod = args.out / 'kernel-modules.tar.gz'
        shutil.copyfile(src_mod, dst_mod)
        components['kernel_modules'] = dst_mod.name
        files[dst_mod.name] = file_digest(dst_mod)

    if has_overlay:
        src_ovl = args.overlay.expanduser().resolve(strict=True)
        validate_overlay_archive(src_ovl)
        dst_ovl = args.out / 'rootfs-overlay.tar.gz'
        shutil.copyfile(src_ovl, dst_ovl)
        components['rootfs_overlay'] = dst_ovl.name
        files[dst_ovl.name] = file_digest(dst_ovl)

    if has_rpms:
        src_rpms = args.rpms.expanduser().resolve(strict=True)
        dst_rpms = args.out / 'rpm-updates.tar.gz'
        if src_rpms.is_dir():
            pack_rpm_dir(src_rpms, dst_rpms)
        else:
            shutil.copyfile(src_rpms, dst_rpms)
        rpm_packages = validate_rpm_updates_archive(dst_rpms)
        components['rpm_updates'] = dst_rpms.name
        files[dst_rpms.name] = file_digest(dst_rpms)

    manifest = {
        'format': 'liuqin-public-update/1',
        'device': 'liuqin',
        'release': '45',
        'update_id': args.update_id,
        'min_base_release': args.min_base_release,
        'summary': args.summary,
        'kernel_release': args.kernel_release,
        'kernel_build_id': args.kernel_build_id,
        'requires_local_preparation': bool(ramdisk_restore),
        'supports_layouts': ['linux-only', 'dual-boot'],
        'firmware_source': {
            'repository': 'https://github.com/yzddmr6/xiaomipad-6pro-mainline',
            'commit': 'f5a535f5c1c980f042b58cb77467ff8f02a5518e',
            'subdirectory': 'device/firmware/usr/lib/firmware',
        },
        'components': components,
        'rpm_packages': rpm_packages,
        'ramdisk_restore': ramdisk_restore,
        'files': files,
    }
    (args.out / 'update.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    write_checksums(args.out)
    print(f'Exported public incremental update {args.update_id}; vendor payloads stripped')


def load_verified_update(base):
    manifest = json.loads((base / 'update.json').read_text())
    if manifest.get('format') != 'liuqin-public-update/1' or manifest.get('device') != 'liuqin':
        raise ValueError('unsupported public incremental update manifest')
    for name, expected in manifest['files'].items():
        if '/' in name or name in ('', '.', '..') or file_digest(base / name) != expected:
            raise ValueError('update payload checksum mismatch: ' + name)
    components = manifest.get('components', {})
    if 'boot' in components and 'kernel_modules' not in components:
        raise ValueError('incremental update with boot image must also carry paired kernel_modules')
    if 'kernel_modules' in components:
        validate_modules_archive(base / components['kernel_modules'], manifest.get('kernel_release'))
    if 'rootfs_overlay' in components:
        validate_overlay_archive(base / components['rootfs_overlay'])
    if 'rpm_updates' in components:
        validate_rpm_updates_archive(base / components['rpm_updates'])
    return manifest


def prepare_update(args):
    base = args.base.expanduser().resolve(strict=True)
    manifest = load_verified_update(base)
    ramdisk_restore = manifest.get('ramdisk_restore', {})
    payloads = {}
    if ramdisk_restore:
        if args.firmware is None:
            raise ValueError('prepare-update requires --firmware to restore stripped ramdisk blobs')
        fw_root = args.firmware.expanduser().resolve(strict=True)
        for records in ramdisk_restore.values():
            for recipe in records:
                key = (recipe['source'], recipe['decode'])
                if key not in payloads:
                    payloads[key] = local_payload(fw_root, recipe)
    print(f'Incremental update {manifest["update_id"]} and required local firmware verified. Nothing written to device.')
    if args.check:
        return

    new_directory(args.out)
    args.out.chmod(0o700)
    components = manifest.get('components', {})
    out_files = {}
    out_components = {}

    for comp_key, filename in (
        ('boot', 'boot.img'),
        ('installer', 'installer.img'),
        ('recovery_ram', 'recovery-ram.img'),
    ):
        if comp_key not in components:
            continue
        template = components[comp_key]
        data = (base / template).read_bytes()
        records = ramdisk_restore.get(filename, [])
        if records:
            entries = read_cpio(boot_parts(data)[2])
            for record in records:
                if record['name'] in entries:
                    raise ValueError('firmware conflicts with a base ramdisk path: ' + record['name'])
                entries[record['name']] = (record['fields'], payloads[(record['source'], record['decode'])])
            data = replace_ramdisk(data, write_cpio(entries))
        (args.out / filename).write_bytes(data)
        out_files[filename] = file_digest(args.out / filename)
        out_components[comp_key] = filename

    for comp_key in ('kernel_modules', 'rootfs_overlay', 'rpm_updates'):
        if comp_key in components:
            name = components[comp_key]
            shutil.copyfile(base / name, args.out / name)
            out_files[name] = file_digest(args.out / name)
            out_components[comp_key] = name

    stock_rom = getattr(args, 'stock_rom', None)
    recovery_dtbo = getattr(args, 'recovery_dtbo', None)
    if stock_rom is not None or recovery_dtbo is not None:
        if 'recovery_ram' not in out_components:
            raise ValueError('this incremental update does not include recovery-ram.base.img')
        dtbo_raw = load_stock_dtbo(stock_rom, recovery_dtbo)
        build_fixed_recovery_image(
            (args.out / 'recovery-ram.img').read_bytes(),
            dtbo_raw,
            args.out / 'recovery-fixed.img',
            avb_key_path=getattr(args, 'avb_key', None),
            rollback_index=1,
        )
        out_files['recovery-fixed.img'] = file_digest(args.out / 'recovery-fixed.img')
        out_components['recovery_fixed'] = 'recovery-fixed.img'

    bundle = {
        'format': 'liuqin-update-bundle/1',
        'device': 'liuqin',
        'release': manifest['release'],
        'update_id': manifest['update_id'],
        'min_base_release': manifest['min_base_release'],
        'summary': manifest['summary'],
        'kernel_release': manifest.get('kernel_release'),
        'kernel_build_id': manifest.get('kernel_build_id'),
        'supports_layouts': manifest.get('supports_layouts', ['linux-only', 'dual-boot']),
        'components': out_components,
        'rpm_packages': manifest.get('rpm_packages', []),
        'files': out_files,
        'file_bytes': {n: (args.out / n).stat().st_size for n in out_files},
        'redistribution': 'private-local-only: contains user-supplied vendor firmware',
        'requires_local_preparation': False,
    }
    (args.out / 'update-bundle.json').write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + '\n')
    write_checksums(args.out)
    print(f'PRIVATE incremental update bundle {manifest["update_id"]} prepared (no password or /home touched).')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('export', help='maintainer: remove vendor firmware from a private build')
    export.add_argument('--bundle', type=Path, required=True)
    export.add_argument('--root', type=Path, required=True)
    export.add_argument('--firmware', type=Path, required=True)
    export.add_argument('--firmware-manifest', type=Path, required=True)
    export.add_argument('--stock-audio', type=Path,
                        help='private stock ROM audio files; stripped and required for local preparation')
    export.add_argument('--recovery-ram', type=Path,
                        help='private Route 3 recovery-ram.img; vendor firmware stripped into recovery-ram.base.img')
    export.add_argument('--kernel-build-id', required=True)
    export.add_argument('--user', default='user')
    export.add_argument('--out', type=Path, required=True)
    local = commands.add_parser('prepare', help='verify inputs and assemble a PRIVATE local bundle')
    local.add_argument('--base', type=Path, required=True)
    local.add_argument('--update-base', type=Path, metavar='DIR',
                       help='optional extracted liuqin-public-update/1 directory to overlay onto --base '
                            '(replaces boot/installer/recovery-ram templates and merges rootfs-overlay)')
    local.add_argument('--firmware', type=Path, required=True,
                       help='locally supplied pinned usr/lib/firmware directory')
    local.add_argument('--out', type=Path)
    local.add_argument('--password-file', type=Path, metavar='FILE',
                       help='read the new tablet password from a private file instead of prompting '
                            '(for an agent; the file must not be world-readable on Unix)')
    local.add_argument('--stock-rom', type=Path, metavar='PATH',
                       help='local HyperOS Fastboot ROM (.tgz or extracted dir) to prepare Route 3 dual-boot '
                            '(extracts dtbo.img + boot.img and builds recovery-fixed.img locally)')
    local.add_argument('--recovery-dtbo', type=Path, metavar='FILE',
                       help='explicit stock dtbo.img (alternative to --stock-rom, pair with --android-boot)')
    local.add_argument('--android-boot', type=Path, metavar='FILE',
                       help='explicit stock Android boot.img (alternative to --stock-rom, pair with --recovery-dtbo)')
    local.add_argument('--avb-key', type=Path, metavar='FILE',
                       help='optional local RSA2048 PEM key for AVB signing of recovery-fixed.img')
    local.add_argument('--check', action='store_true', help='only verify, no password prompt or outputs')
    verify = commands.add_parser('verify', help='check the public base payload hashes')
    verify.add_argument('--base', type=Path, required=True)

    exp_upd = commands.add_parser('export-update',
                                  help='maintainer: export a firmware-free incremental update base')
    exp_upd.add_argument('--update-id', required=True)
    exp_upd.add_argument('--summary', required=True)
    exp_upd.add_argument('--min-base-release', default='v0.2.0-beta.1')
    exp_upd.add_argument('--boot', type=Path)
    exp_upd.add_argument('--installer', type=Path)
    exp_upd.add_argument('--recovery-ram', type=Path)
    exp_upd.add_argument('--modules', type=Path,
                         help='paired kernel-modules.tar.gz containing ./usr/lib/modules/<kernel-release>/...')
    exp_upd.add_argument('--overlay', type=Path,
                         help='optional rootfs-overlay.tar.gz (must not touch /home, /etc/shadow, or private dirs)')
    exp_upd.add_argument('--rpms', type=Path,
                         help='optional directory of .rpm files or rpm-updates.tar.gz (must not contain liuqin-firmware)')
    exp_upd.add_argument('--kernel-release')
    exp_upd.add_argument('--kernel-build-id')
    exp_upd.add_argument('--firmware', type=Path)
    exp_upd.add_argument('--firmware-manifest', type=Path)
    exp_upd.add_argument('--out', type=Path, required=True)

    ver_upd = commands.add_parser('verify-update', help='check a public incremental update base')
    ver_upd.add_argument('--base', type=Path, required=True)

    prep_upd = commands.add_parser('prepare-update',
                                   help='verify and assemble a PRIVATE local incremental update bundle')
    prep_upd.add_argument('--base', type=Path, required=True)
    prep_upd.add_argument('--firmware', type=Path,
                          help='locally supplied pinned usr/lib/firmware directory')
    prep_upd.add_argument('--out', type=Path)
    prep_upd.add_argument('--stock-rom', type=Path, metavar='PATH',
                          help='local HyperOS Fastboot ROM (.tgz or dir) to also synthesize recovery-fixed.img')
    prep_upd.add_argument('--recovery-dtbo', type=Path, metavar='FILE',
                          help='explicit stock dtbo.img (alternative to --stock-rom for recovery-fixed.img)')
    prep_upd.add_argument('--avb-key', type=Path, metavar='FILE',
                          help='optional local RSA2048 PEM key for AVB signing of recovery-fixed.img')
    prep_upd.add_argument('--check', action='store_true', help='only verify, no outputs')

    args = parser.parse_args()
    try:
        if args.command == 'export':
            export_base(args)
        elif args.command == 'verify':
            load_verified(args.base)
            print('Public base payload checksums verified')
        elif args.command == 'export-update':
            export_update(args)
        elif args.command == 'verify-update':
            load_verified_update(args.base)
            print('Public incremental update checksums and invariants verified')
        elif args.command == 'prepare-update':
            if not args.check and args.out is None:
                parser.error('prepare-update needs --out unless --check is used')
            prepare_update(args)
        else:
            if not args.check and args.out is None:
                parser.error('prepare needs --out unless --check is used')
            prepare(args)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Image preparation stopped: {error}\n')


if __name__ == '__main__':
    main()
