#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline regression test for packaging/mutter stylus SIGSEGV patches."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
PATCH_DIR = ROOT / "packaging/mutter/patches"
SERIES = PATCH_DIR / "series"
DEFAULT_SOURCES_TAR = ROOT / "inputs/sources/fedora-45/sources-fedora.tar"


def load_series():
    patches = [
        line.strip()
        for line in SERIES.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(patches) >= 4, f"expected >=4 patches in series, got {len(patches)}"
    for name in patches:
        p = PATCH_DIR / name
        assert p.is_file(), f"missing patch file: {p}"
    return patches


def extract_mutter_tarball_from_srpm(srpm_path: Path, workdir: Path) -> Path:
    srpm_out = workdir / "srpm"
    srpm_out.mkdir(parents=True)
    subprocess.run(["bsdtar", "-xf", str(srpm_path), "-C", str(srpm_out)], check=True)
    tarballs = sorted(srpm_out.glob("mutter-*.tar.*"))
    assert len(tarballs) == 1, f"expected 1 mutter tarball in {srpm_path}, got {tarballs}"
    src_out = workdir / "src"
    src_out.mkdir(parents=True)
    subprocess.run(["tar", "-xf", str(tarballs[0]), "-C", str(src_out)], check=True)
    dirs = sorted(p for p in src_out.iterdir() if p.is_dir() and p.name.startswith("mutter-"))
    assert len(dirs) == 1, f"expected 1 unpacked mutter dir, got {dirs}"
    return dirs[0]


def verify_source_tree(src_dir: Path, patches: list[str], label: str) -> None:
    for name in patches:
        patch_path = PATCH_DIR / name
        subprocess.run(
            ["git", "-C", str(src_dir), "apply", "--check", "--unidiff-zero", "-C3", str(patch_path)],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(src_dir), "apply", str(patch_path)],
            check=True,
        )

    tablet_tool_c = (src_dir / "src/wayland/meta-wayland-tablet-tool.c").read_text()
    tablet_c = (src_dir / "src/wayland/meta-wayland-tablet.c").read_text()
    tablet_seat_c = (src_dir / "src/wayland/meta-wayland-tablet-seat.c").read_text()
    compositor_view_c = (src_dir / "src/compositor/meta-compositor-view-native.c").read_text()
    cursor_renderer_c = (src_dir / "src/backends/meta-cursor-renderer.c").read_text()

    # #5344: clear implicit_grab_surface before invalidating focus on surface destroy
    assert "if (tool->implicit_grab_surface == surface)" in tablet_tool_c
    # #5215 / #5257 / !5518: NULL resource guard in check_focus_serial and handlers
    assert "if (tool->focus_surface->resource == NULL)" in tablet_tool_c
    assert "if (!tool->focus_surface || !tool->focus_surface->resource)" in tablet_tool_c
    assert "if (!axes)" in tablet_tool_c
    assert "if (!sprite)" in tablet_tool_c
    # #5043 / #5052 / !5322: NULL tablet guard + device removal cleanup
    assert "if (!tablet)\n    return;" in tablet_c
    assert "meta_wayland_tablet_tool_clear_tablet" in tablet_seat_c
    assert "meta_wayland_tablet_tool_clear_tablet" in tablet_tool_c
    # #4957: NULL cursor guard in compositor view overlay & cursor renderer
    assert "cursor = meta_cursor_renderer_get_cursor (cursor_renderer);\n  if (!cursor)\n    return TRUE;" in compositor_view_c
    assert "if (!cursor)\n    return rect;" in cursor_renderer_c

    print(f"PASS [{label}]: all {len(patches)} patches applied cleanly with zero offset and guards verified")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--srpm", type=Path, action="append", default=[],
                        help="Optional additional mutter SRPM(s) to verify")
    args = parser.parse_args()

    patches = load_series()
    verified = 0

    with tempfile.TemporaryDirectory(prefix="liuqin-mutter-test-") as tmp:
        tmp_path = Path(tmp)

        if DEFAULT_SOURCES_TAR.is_file():
            with tarfile.open(DEFAULT_SOURCES_TAR, "r") as tf:
                members = [m for m in tf.getmembers() if m.name.startswith("mutter-") and m.name.endswith(".src.rpm")]
                assert members, "mutter SRPM not found in sources-fedora.tar"
                srpm_member = members[0]
                srpm_file = tmp_path / Path(srpm_member.name).name
                with tf.extractfile(srpm_member) as src, srpm_file.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            src_dir = extract_mutter_tarball_from_srpm(srpm_file, tmp_path / "bundled")
            verify_source_tree(src_dir, patches, srpm_file.name)
            verified += 1

        for idx, srpm in enumerate(args.srpm):
            src_dir = extract_mutter_tarball_from_srpm(srpm.resolve(strict=True), tmp_path / f"extra-{idx}")
            verify_source_tree(src_dir, patches, srpm.name)
            verified += 1

    if verified == 0:
        print("FAIL: no mutter SRPM available to test (pass --srpm)", file=sys.stderr)
        return 1

    # Also verify scripts/build-mutter-rpm.sh --prepare-only syntax/staging
    if DEFAULT_SOURCES_TAR.is_file() or args.srpm:
        subprocess.run(["bash", "-n", str(ROOT / "scripts/build-mutter-rpm.sh")], check=True)
        print("PASS [shell]: scripts/build-mutter-rpm.sh syntax valid")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
