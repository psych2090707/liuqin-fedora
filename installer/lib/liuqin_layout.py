#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Upstream: xiaomipad-6pro-mainline commit f5a535f5c1c980f042b58cb77467ff8f02a5518e
#           tools/lib/liuqin_layout.py (MIT).  Copied verbatim: pure layout
#           arithmetic, distribution-neutral.
"""Partition layout engine for the liuqin installer.

One engine serves both installation modes.  Slot assignment is not a layout
decision and is not made here: the installer (``tools/install-liuqin.py``,
``boot_slots``) boots both systems from slot A in the dual layout, with the
Android boot image rotated through ``boot_a`` by ``liuqin-switch``, and keeps
Ubuntu in slot B in the Linux-only layout.  The modes differ here only in the
size given to the Android ``userdata`` partition and in whether the Android
system is provisioned at all.

The tail of ``sda`` is laid out as::

    userdata (Android, shrunk in place)  ->  linux_root  ->  linux_home

``userdata`` is the last partition on the disk and nothing follows it, so no
existing partition ever moves.  ``userdata`` keeps its original type GUID,
unique GUID, name and attribute bits; only its end sector changes.  With an
Android size of zero the partition is deleted outright and Ubuntu receives the
whole tail.

Every function here is pure: it parses ``sgdisk`` output, computes a plan and
renders the ``sgdisk`` arguments that realize it.  Nothing in this module opens
a device, so the same code runs against the tablet and against the synthetic
disk image used by ``tests/installer-layout.py``.
"""
from __future__ import annotations

import re

GIB = 1024 ** 3
MIB = 1024 ** 2

# The only logical sector size this device port supports.  The test image uses
# 512-byte sectors with identical byte geometry, so the engine itself works in
# bytes and converts at the sgdisk boundary; the 4096-byte requirement is a
# device-identity check, enforced separately by check_stock_device().
DEVICE_SECTOR_SIZE = 4096
STOCK_PARTITION_COUNT = 35
ALIGNMENT = 4 * MIB

USERDATA_NAME = 'userdata'
BOOT_STORE_NAME = 'linux_boot'
ROOT_NAME = 'linux_root'
HOME_NAME = 'linux_home'
BOOT_STORE_LABEL = 'LIUQIN_BOOT'
ROOT_LABEL = 'LIUQIN_ROOT'
HOME_LABEL = 'LIUQIN_HOME'
METADATA_NAME = 'metadata'
LINUX_TYPECODE = '8300'

# Partition numbers for the new entries.  The stock table holds 64 entries
# and uses 35, so these are always free; addressing them by a fixed number
# keeps the plan reproducible whether or not userdata is deleted.
# In linux-only / legacy dual: 36=linux_root, 37=linux_home.
# In Route 3 dual-boot: 36=linux_boot (LIUQIN_BOOT), 37=linux_root, [38=linux_home].
ROOT_NUMBER = 36
HOME_NUMBER = 37
BOOT_STORE_NUMBER = 36
DUAL_BOOT_ROOT_NUMBER = 37
DUAL_BOOT_HOME_NUMBER = 38

MIN_ANDROID = 16 * GIB
MIN_BOOT_STORE = 1 * GIB
MIN_ROOT = 16 * GIB
MIN_HOME = 8 * GIB

MODES = ('linux-only', 'dual', 'dual-boot')
DEFAULT_SIZES = {'dual': ('96G', '32G'), 'linux-only': ('0', '32G'), 'dual-boot': ('50%', '0')}
DEFAULT_BOOT_STORE = '2G'

# Bytes zeroed at the head of userdata and metadata so that Android reformats
# them on first boot instead of finding stale FBE keys, and so that no stale
# LIUQIN_ROOT ext4 superblock survives where the old whole-userdata root was.
WIPE_BYTES = 16 * MIB


# The factory partition table of the 256 GB liuqin, taken from a read-only
# inventory of a real tablet: partition numbers, sector bounds and names only.
# No per-device identifier -- disk GUID, partition GUIDs, serial -- is recorded
# here.  It serves the offline layout preview that the confirmation prompt
# prints and the synthetic disk that tests/installer-layout.py builds.
STOCK_TOTAL_SECTORS = 61731840
STOCK_FIRST_USABLE = 6
STOCK_LAST_USABLE = 61731834
STOCK_ENTRIES = 64
STOCK_TABLE = (
    (1, 6, 7, 'switch'),
    (2, 8, 15, 'ssd'),
    (3, 16, 23, 'dbg'),
    (4, 24, 31, 'bk01'),
    (5, 32, 63, 'bk02'),
    (6, 64, 127, 'bk03'),
    (7, 128, 255, 'bk04'),
    (8, 256, 383, 'keystore'),
    (9, 384, 511, 'frp'),
    (10, 512, 1023, 'countrycode'),
    (11, 1024, 2047, 'misc'),
    (12, 2048, 4095, 'bk05'),
    (13, 4096, 6143, 'logfs'),
    (14, 6144, 8191, 'ffu'),
    (15, 8192, 12287, 'oops'),
    (16, 12288, 16383, 'devinfo'),
    (17, 16384, 32767, 'metadata'),
    (18, 32768, 36863, 'bk06'),
    (19, 36864, 45055, 'bk07'),
    (20, 45056, 61439, 'bk08'),
    (21, 61440, 77823, 'persist'),
    (22, 77824, 94207, 'persistbak'),
    (23, 94208, 102399, 'mtdblk'),
    (24, 102400, 117247, 'crash_history'),
    (25, 117248, 141823, 'minidump'),
    (26, 141824, 218623, 'rawdump'),
    (27, 218624, 480767, 'cust'),
    (28, 480768, 2708991, 'super'),
    (29, 2708992, 2709023, 'vbmeta_system_a'),
    (30, 2709024, 2709055, 'vbmeta_system_b'),
    (31, 2709056, 2716159, 'bk010'),
    (32, 2716160, 2717183, 'mem'),
    (33, 2717184, 2725375, 'mbnconfig'),
    (34, 2725376, 2758143, 'rescue'),
    (35, 2758144, 61731834, 'userdata'),
)


def reference_stock_disk(sector_size=DEVICE_SECTOR_SIZE, scale=1):
    """The factory table as a Disk.  ``scale`` restates it in smaller sectors."""
    return Disk(sector_size, STOCK_TOTAL_SECTORS * scale, STOCK_FIRST_USABLE * scale,
                (STOCK_LAST_USABLE + 1) * scale - 1, STOCK_ENTRIES,
                [Partition(number, first * scale, (last + 1) * scale - 1, name, sector_size)
                 for number, first, last, name in STOCK_TABLE])


class LayoutError(Exception):
    """A layout request that must stop the installation before any write."""


def human(size):
    """Render a byte count the way the plan table and the error texts do."""
    for unit, scale in (('TiB', 1024 ** 4), ('GiB', GIB), ('MiB', MIB), ('KiB', 1024)):
        if size >= scale:
            return f'{size / scale:.1f} {unit}'
    return f'{size} B'


def parse_size(text, region):
    """Parse NNG / NNM / NN% / 0 against the total size of the tail region."""
    value = str(text).strip().upper()
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([%KMGT]?)I?B?', value)
    if not match:
        raise LayoutError('size must be given as NNG, NNM or NN%: ' + value)
    number = float(match[1])
    unit = match[2]
    if unit == '%':
        if not 0 <= number <= 100:
            raise LayoutError('a percentage must be between 0 and 100: ' + value)
        return int(region * number / 100)
    scale = {'': 1, 'K': 1024, 'M': MIB, 'G': GIB, 'T': 1024 ** 4}[unit]
    return int(number * scale)


def align_up(offset, alignment=ALIGNMENT):
    return -(-offset // alignment) * alignment


class Partition:
    def __init__(self, number, first_sector, last_sector, name, sector_size):
        self.number = number
        self.first_sector = first_sector
        self.last_sector = last_sector
        self.name = name
        self.sector_size = sector_size

    @property
    def start(self):
        return self.first_sector * self.sector_size

    @property
    def end(self):
        """Exclusive byte offset of the partition end."""
        return (self.last_sector + 1) * self.sector_size

    @property
    def size(self):
        return self.end - self.start


class Disk:
    """The parts of an ``sgdisk -p`` report this engine needs."""

    def __init__(self, sector_size, total_sectors, first_usable, last_usable,
                 entry_count, partitions):
        self.sector_size = sector_size
        self.total_sectors = total_sectors
        self.first_usable = first_usable
        self.last_usable = last_usable
        self.entry_count = entry_count
        self.partitions = partitions

    def by_name(self, name):
        found = [item for item in self.partitions if item.name == name]
        if len(found) > 1:
            raise LayoutError('the partition table has more than one ' + name)
        return found[0] if found else None

    @property
    def usable_end(self):
        """Exclusive byte offset one past the last usable sector."""
        return (self.last_usable + 1) * self.sector_size


PRINT_ROW = re.compile(r'^\s*(\d+)\s+(\d+)\s+(\d+)\s+'
                       r'\d+(?:\.\d+)?\s+\S+\s+[0-9A-Fa-f]{4}\s+(\S.*?)\s*$')


def parse_print(text):
    """Parse the output of ``sgdisk -p DEVICE``."""

    def one(pattern, label, group=1):
        match = re.search(pattern, text, re.MULTILINE)
        if not match:
            raise LayoutError('cannot read ' + label + ' from the partition table report')
        return int(match[group])

    sector_size = one(r'^Sector size \(logical(?:/physical)?\):\s*(\d+)', 'the sector size')
    total = one(r'^Disk\s+\S+:\s*(\d+)\s+sectors', 'the disk size')
    first = one(r'^First usable sector is (\d+), last usable sector is (\d+)', 'the usable range')
    last = one(r'^First usable sector is (\d+), last usable sector is (\d+)', 'the usable range', 2)
    entries = one(r'^Partition table holds up to (\d+) entries', 'the table capacity')
    partitions = []
    body = text.split('Number  Start (sector)', 1)
    if len(body) == 2:
        for line in body[1].splitlines()[1:]:
            match = PRINT_ROW.match(line)
            if match:
                partitions.append(Partition(int(match[1]), int(match[2]), int(match[3]),
                                            match[4], sector_size))
    partitions.sort(key=lambda item: item.first_sector)
    return Disk(sector_size, total, first, last, entries, partitions)


def parse_info(text):
    """Parse the output of ``sgdisk -i N DEVICE`` into the fields we preserve."""

    def one(pattern, label):
        match = re.search(pattern, text, re.MULTILINE)
        if not match:
            raise LayoutError('cannot read ' + label + ' from the partition report')
        return match[1]

    return {'typecode': one(r'^Partition GUID code:\s*([0-9A-Fa-f-]+)', 'the partition type'),
            'guid': one(r'^Partition unique GUID:\s*([0-9A-Fa-f-]+)', 'the partition GUID'),
            'first_sector': int(one(r'^First sector:\s*(\d+)', 'the first sector')),
            'last_sector': int(one(r'^Last sector:\s*(\d+)', 'the last sector')),
            'attributes': one(r'^Attribute flags:\s*([0-9A-Fa-f]+)', 'the attribute flags'),
            'name': one(r"^Partition name:\s*'(.*)'", 'the partition name')}


def classify(disk):
    """Return 'stock', 'split' or 'unknown' for the table we are about to edit.

    'unknown' is a refusal, not a mode: this installer only understands a table
    it laid out itself and the untouched factory table.
    """
    userdata = disk.by_name(USERDATA_NAME)
    boot_store = disk.by_name(BOOT_STORE_NAME)
    root = disk.by_name(ROOT_NAME)
    home = disk.by_name(HOME_NAME)
    last = disk.partitions[-1] if disk.partitions else None
    if root is not None:
        if last is not None and last.name in (ROOT_NAME, HOME_NAME):
            return 'split'
        return 'unknown'
    if home is not None or boot_store is not None:
        return 'unknown'
    if (userdata is not None and last is userdata
            and len(disk.partitions) == STOCK_PARTITION_COUNT
            and userdata.last_sector == disk.last_usable):
        return 'stock'
    return 'unknown'


def check_stock_device(disk):
    """Hard device-identity checks on top of the Fastboot product check."""
    if disk.sector_size != DEVICE_SECTOR_SIZE:
        raise LayoutError(
            f'the disk reports {disk.sector_size}-byte logical sectors, not '
            f'{DEVICE_SECTOR_SIZE} —— 该设备不是受支持的小米平板 6 Pro（liuqin）')
    if len(disk.partitions) != STOCK_PARTITION_COUNT:
        raise LayoutError(
            f'the stock table has {STOCK_PARTITION_COUNT} partitions, this disk has '
            f'{len(disk.partitions)} —— 分区布局已被修改，拒绝继续')
    userdata = disk.by_name(USERDATA_NAME)
    if userdata is None or disk.partitions[-1] is not userdata:
        raise LayoutError('userdata is not the last partition on the disk'
                          ' —— 分区布局已被修改，拒绝继续')
    if userdata.last_sector != disk.last_usable:
        raise LayoutError('userdata does not run to the last usable sector'
                          ' —— 分区布局已被修改，拒绝继续')
    free = disk.entry_count - len(disk.partitions)
    if free < 2:
        raise LayoutError(f'the partition table has only {free} free entries; two are needed')


class Entry:
    def __init__(self, number, name, start, end, action, detail):
        self.number = number
        self.name = name
        self.start = start          # inclusive byte offset
        self.end = end              # exclusive byte offset
        self.action = action
        self.detail = detail

    @property
    def size(self):
        return self.end - self.start

    def first_sector(self, sector_size):
        return self.start // sector_size

    def last_sector(self, sector_size):
        return self.end // sector_size - 1


class Plan:
    def __init__(self, mode, disk, entries, region_start, region_end, keep_home=False):
        self.mode = mode
        self.disk = disk
        self.entries = entries
        self.region_start = region_start
        self.region_end = region_end
        self.keep_home = keep_home

    def entry(self, name):
        return next((item for item in self.entries if item.name == name), None)

    def table(self):
        """The plan table printed before the confirmation prompt."""
        sector = self.disk.sector_size
        lines = [f'{"Partition":<12} {"Start (sector)":>15} {"Size":>12}  Action',
                 f'{"-" * 12} {"-" * 15} {"-" * 12}  {"-" * 40}']
        for item in self.entries:
            start = '-' if item.action == 'delete' else str(item.first_sector(sector))
            size = '-' if item.action == 'delete' else human(item.size)
            lines.append(f'{item.name:<12} {start:>15} {size:>12}  {item.detail}')
        return '\n'.join(lines)


def _feasible(region, label, minimum, others):
    largest = region - others
    return (f'{label} must be between {human(minimum)} and {human(largest)} '
            f'on this {human(region)} region')


def plan_layout(disk, mode, android, root, keep_home=False, boot_store=0):
    """Compute the tail layout.  ``android``, ``root`` and ``boot_store`` are byte counts."""
    if mode not in MODES:
        raise LayoutError('unknown layout mode: ' + str(mode))
    userdata = disk.by_name(USERDATA_NAME)
    if userdata is None:
        raise LayoutError('the partition table has no userdata partition')
    region_start = userdata.start
    region_end = disk.usable_end
    region = region_end - region_start
    if mode == 'dual-boot':
        if android == 0:
            raise LayoutError('dual-boot layout needs a non-zero --android-size; use'
                              ' --layout linux-only to remove Android entirely')
        if boot_store == 0:
            boot_store = parse_size(DEFAULT_BOOT_STORE, region)
        if boot_store < MIN_BOOT_STORE:
            raise LayoutError('--boot-store-size ' + human(boot_store) + ' is too small: '
                              'linux_boot must be at least ' + human(MIN_BOOT_STORE))
        if android < MIN_ANDROID:
            raise LayoutError('--android-size ' + human(android) + ' is too small: '
                              + _feasible(region, 'the Android userdata partition', MIN_ANDROID,
                                          align_up(boot_store) + MIN_ROOT))
        entries = []
        cursor = region_start
        ud_end = align_up(cursor + android)
        entries.append(Entry(userdata.number, USERDATA_NAME, cursor, ud_end, 'shrink',
                             f'shrink from {human(userdata.size)} '
                             '(keep type GUID, unique GUID and attributes)'))
        cursor = ud_end
        boot_end = align_up(cursor + boot_store)
        if boot_end + MIN_ROOT > region_end:
            raise LayoutError(
                'the requested sizes leave less than ' + human(MIN_ROOT) + ' for linux_root: '
                + _feasible(region, 'the Android userdata partition', MIN_ANDROID,
                            align_up(boot_store) + MIN_ROOT))
        entries.append(Entry(BOOT_STORE_NUMBER, BOOT_STORE_NAME, cursor, boot_end, 'create',
                             f'create ext4 LABEL={BOOT_STORE_LABEL} (Route 3 dual-boot store)'))
        cursor = boot_end
        if root == 0:
            entries.append(Entry(DUAL_BOOT_ROOT_NUMBER, ROOT_NAME, cursor, region_end, 'create',
                                 f'create ext4 LABEL={ROOT_LABEL} (Fedora system + /home)'))
        else:
            if root < MIN_ROOT:
                raise LayoutError('--root-size ' + human(root) + ' is too small: '
                                  + _feasible(region, 'linux_root', MIN_ROOT,
                                              MIN_HOME + (cursor - region_start)))
            root_end = align_up(cursor + root)
            if root_end + MIN_HOME > region_end:
                raise LayoutError(
                    'the requested sizes leave less than ' + human(MIN_HOME) + ' for linux_home: '
                    + _feasible(region, 'linux_root', MIN_ROOT, MIN_HOME + (cursor - region_start)))
            entries.append(Entry(DUAL_BOOT_ROOT_NUMBER, ROOT_NAME, cursor, root_end, 'create',
                                 f'create ext4 LABEL={ROOT_LABEL} (Fedora system)'))
            entries.append(Entry(DUAL_BOOT_HOME_NUMBER, HOME_NAME, root_end, region_end, 'create',
                                 f'create ext4 LABEL={HOME_LABEL} (mounted at /home)'))
        for item in entries:
            if item.end > region_end or item.start < region_start:
                raise LayoutError('the computed layout leaves the usable area of the disk')
            if item.start % disk.sector_size or item.end % disk.sector_size:
                raise LayoutError('the computed layout is not a whole number of sectors')
        return Plan(mode, disk, entries, region_start, region_end, keep_home)
    if mode == 'dual' and android == 0:
        raise LayoutError('dual layout needs a non-zero --android-size; use'
                          ' --layout linux-only to remove Android entirely')
    if android and android < MIN_ANDROID:
        raise LayoutError('--android-size ' + human(android) + ' is too small: '
                          + _feasible(region, 'the Android userdata partition', MIN_ANDROID,
                                      MIN_ROOT + MIN_HOME))
    if root < MIN_ROOT:
        raise LayoutError('--root-size ' + human(root) + ' is too small: '
                          + _feasible(region, 'linux_root', MIN_ROOT, MIN_HOME + android))
    entries = []
    cursor = region_start
    if android:
        end = align_up(cursor + android)
        entries.append(Entry(userdata.number, USERDATA_NAME, cursor, end, 'shrink',
                             f'shrink from {human(userdata.size)} '
                             '(keep type GUID, unique GUID and attributes)'))
        cursor = end
    else:
        entries.append(Entry(userdata.number, USERDATA_NAME, region_start, region_end, 'delete',
                             'delete (Ubuntu takes the whole tail; no Android data partition)'))
        cursor = align_up(cursor)
    root_end = align_up(cursor + root)
    if root_end + MIN_HOME > region_end:
        raise LayoutError(
            'the requested sizes leave less than ' + human(MIN_HOME) + ' for linux_home: '
            + _feasible(region, 'linux_root', MIN_ROOT, MIN_HOME + align_up(android)))
    entries.append(Entry(ROOT_NUMBER, ROOT_NAME, cursor, root_end, 'create',
                         # FEDORA: user-facing label only; the engine is
                         # distribution-neutral (upstream says Ubuntu).
                         f'create ext4 LABEL={ROOT_LABEL} (Fedora system)'))
    entries.append(Entry(HOME_NUMBER, HOME_NAME, root_end, region_end, 'create',
                         f'create ext4 LABEL={HOME_LABEL} (mounted at /home)'))
    if entries[-1].size < MIN_HOME:
        raise LayoutError('linux_home would be ' + human(entries[-1].size) + ', below the '
                          + human(MIN_HOME) + ' minimum')
    for item in entries:
        if item.action == 'delete':
            continue
        if item.end > region_end or item.start < region_start:
            raise LayoutError('the computed layout leaves the usable area of the disk')
        if item.start % disk.sector_size or item.end % disk.sector_size:
            raise LayoutError('the computed layout is not a whole number of sectors')
    return Plan(mode, disk, entries, region_start, region_end, keep_home)


def sgdisk_arguments(plan, device, userdata_info):
    """Render one sgdisk invocation that realizes the whole plan at once.

    A single invocation means a single partition-table write, so the table is
    never left half-edited by a command that dies between two writes.
    """
    sector = plan.disk.sector_size
    # Explicit absolute sectors only: the engine has already aligned every
    # boundary, and sgdisk must not nudge them to its own idea of alignment.
    arguments = ['--set-alignment=1']
    userdata = plan.entry(USERDATA_NAME)
    arguments.append(f'--delete={userdata.number}')
    if userdata.action != 'delete':
        if userdata.first_sector(sector) != userdata_info['first_sector']:
            raise LayoutError('userdata would move; only shrinking in place is supported')
        arguments += [
            f'--new={userdata.number}:{userdata.first_sector(sector)}:{userdata.last_sector(sector)}',
            f'--typecode={userdata.number}:' + userdata_info['typecode'],
            f'--partition-guid={userdata.number}:' + userdata_info['guid'],
            f'--change-name={userdata.number}:' + USERDATA_NAME,
            f'--attributes={userdata.number}:=:' + userdata_info['attributes'],
        ]
    for item in plan.entries:
        if item.name == USERDATA_NAME:
            continue
        arguments += [
            f'--new={item.number}:{item.first_sector(sector)}:{item.last_sector(sector)}',
            f'--typecode={item.number}:' + LINUX_TYPECODE,
            f'--change-name={item.number}:' + item.name,
        ]
    return arguments + [device]


def verify_applied(disk, plan):
    """Compare a freshly re-read table with the plan; raise on any difference."""
    sector = disk.sector_size
    for item in plan.entries:
        found = disk.by_name(item.name)
        if item.action == 'delete':
            if found is not None:
                raise LayoutError(item.name + ' still exists after the partition-table edit')
            continue
        if found is None:
            raise LayoutError(item.name + ' is missing after the partition-table edit')
        if (found.first_sector != item.first_sector(sector)
                or found.last_sector != item.last_sector(sector)):
            raise LayoutError(
                f'{item.name} landed at {found.first_sector}-{found.last_sector}, '
                f'not {item.first_sector(sector)}-{item.last_sector(sector)}')
    return True


def verify_preserved(before, after):
    """userdata keeps its identity across the edit; only its end sector moves."""
    for field in ('typecode', 'guid', 'attributes', 'name', 'first_sector'):
        if str(before[field]).lower() != str(after[field]).lower():
            raise LayoutError('userdata ' + field.replace('_', ' ') + ' changed across the edit: '
                              f'{before[field]} -> {after[field]}')
    return True


def resolve_sizes(mode, android, root, region, boot_store=None):
    """Apply the per-mode defaults, then parse sizes against the region."""
    default_android, default_root = DEFAULT_SIZES[mode]
    a_bytes = parse_size(default_android if android is None else android, region)
    r_bytes = parse_size(default_root if root is None else root, region)
    if boot_store is None:
        return (a_bytes, r_bytes)
    b_bytes = parse_size(DEFAULT_BOOT_STORE if boot_store == 'default' else boot_store, region)
    return (a_bytes, r_bytes, b_bytes)
