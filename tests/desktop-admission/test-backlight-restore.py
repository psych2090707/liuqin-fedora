#!/usr/bin/python3
# SPDX-License-Identifier: MIT
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "packaging/device/helpers/liuqin-backlight-restore"


class TestBacklightRestore(unittest.TestCase):
    def test_cases(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            panel = root / "ktz8866-backlight"
            panel.mkdir()
            (panel / "max_brightness").write_text("2047\n")
            (panel / "actual_brightness").symlink_to("brightness")
            store = root / "store"
            store.mkdir()
            saved = store / "platform-984000.i2c:backlight:ktz8866-backlight"

            for sample, current, expected in [
                (None, 0, 1500),
                (1697, 1500, 1697),
                (20, 1500, 103),
                (103, 0, 103),
                (2047, 20, 2047),
                (0, 20, 1500),
                (2048, 1697, 1500),
                ("bogus", 1697, 1500),
            ]:
                if sample is None:
                    saved.unlink(missing_ok=True)
                else:
                    saved.write_text(f"{sample}\n")
                (panel / "brightness").write_text(f"{current}\n")
                (panel / "bl_power").write_text("4\n")
                subprocess.run(
                    ["bash", str(SCRIPT), "--root", str(root), "--restore-from", str(store)],
                    check=True,
                )
                self.assertEqual(int((panel / "brightness").read_text()), expected)
                self.assertEqual(int((panel / "bl_power").read_text()), 0)

            # Most recent valid file wins when multiple records exist.
            saved.write_text("900\n")
            newer = store / "backlight:ktz8866-backlight"
            newer.write_text("1200\n")
            os.utime(saved, (1000, 1000))
            os.utime(newer, (2000, 2000))
            subprocess.run(
                ["bash", str(SCRIPT), "--root", str(root), "--restore-from", str(store)],
                check=True,
            )
            self.assertEqual(int((panel / "brightness").read_text()), 1200)


if __name__ == "__main__":
    unittest.main()
