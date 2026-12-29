#!/usr/bin/python3
# SPDX-License-Identifier: MIT
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

MOD_PATH = Path(__file__).resolve().parents[2] / "packaging/device/helpers/liuqin-rtc-clock"
from importlib.machinery import SourceFileLoader
spec = importlib.util.spec_from_loader("liuqin_rtc_clock", SourceFileLoader("liuqin_rtc_clock", str(MOD_PATH)))
rtc_clock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rtc_clock)


class TestRtcClock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rtc = self.root / "rtc0"
        self.rtc.mkdir()
        (self.rtc / "name").write_text("rtc-pm8xxx 2000000.pmic:rtc@6000\n", encoding="ascii")
        (self.rtc / "since_epoch").write_text("8000\n", encoding="ascii")
        self.state = self.root / "state" / "calibration"
        self.now = int(time.time())
        rtc_clock.save(
            rtc_dir=self.rtc,
            state_path=self.state,
            sync_check=lambda: True,
            now_fn=lambda: self.now,
        )
        os.utime(self.state, (self.now, self.now))

    def test_offline_restore(self):
        (self.rtc / "since_epoch").write_text("8500\n", encoding="ascii")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        setter = MagicMock()
        res = rtc_clock.restore(
            rtc_dir=self.rtc,
            state_path=self.state,
            sync_check=lambda: False,
            now_fn=lambda: self.now,
            settime_fn=setter,
        )
        self.assertEqual(res, (self.now + 500, 8500, 500))
        setter.assert_called_once_with(time.CLOCK_REALTIME, self.now + 500)

    def test_already_synced_or_ahead(self):
        (self.rtc / "since_epoch").write_text("8500\n", encoding="ascii")
        setter = MagicMock()
        self.assertIsNone(rtc_clock.restore(
            rtc_dir=self.rtc, state_path=self.state,
            sync_check=lambda: True, now_fn=lambda: self.now, settime_fn=setter,
        ))
        self.assertIsNone(rtc_clock.restore(
            rtc_dir=self.rtc, state_path=self.state,
            sync_check=lambda: False, now_fn=lambda: self.now + 900, settime_fn=setter,
        ))
        setter.assert_not_called()

    def test_rejects_reset_wrap_and_wrong_driver(self):
        setter = MagicMock()
        for bad in ["0", "-1", "7999", str(8000 + rtc_clock.MAX_AGE + 1), "abc"]:
            (self.rtc / "since_epoch").write_text(f"{bad}\n", encoding="ascii")
            with self.assertRaises(ValueError):
                rtc_clock.restore(
                    rtc_dir=self.rtc, state_path=self.state,
                    sync_check=lambda: False, now_fn=lambda: self.now, settime_fn=setter,
                )
        (self.rtc / "since_epoch").write_text("8500\n", encoding="ascii")
        (self.rtc / "name").write_text("other-rtc\n", encoding="ascii")
        with self.assertRaises(ValueError):
            rtc_clock.restore(
                rtc_dir=self.rtc, state_path=self.state,
                sync_check=lambda: False, now_fn=lambda: self.now, settime_fn=setter,
            )
        setter.assert_not_called()

    def test_unsynced_save_preserves_old_record(self):
        with self.assertRaises(ValueError):
            rtc_clock.save(
                rtc_dir=self.rtc, state_path=self.state,
                sync_check=lambda: False, now_fn=lambda: self.now + 100,
            )
        self.assertEqual(self.state.read_text(encoding="ascii"), f"8000 {self.now}\n")

    def test_interrupted_save_preserves_old_record(self):
        with patch.object(os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                rtc_clock.save(
                    rtc_dir=self.rtc, state_path=self.state,
                    sync_check=lambda: True, now_fn=lambda: self.now + 100,
                )
        self.assertEqual(self.state.read_text(encoding="ascii"), f"8000 {self.now}\n")


if __name__ == "__main__":
    unittest.main()
