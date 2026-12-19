"""0.7 transfer policy: windows in Malcolm's zone, overnight windows, caps, conversion from 0.6."""

import datetime as dt
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import transfer_policy as tp  # noqa: E402

AMS = ZoneInfo("Europe/Amsterdam")


def window(kind="download", days=(0, 1, 2, 3, 4, 5, 6), start="22:00", end="06:00", rate=0, unit="kbit", mb=0):
    return dict(type=kind, days=list(days), start=start, end=end, rate=rate, unit=unit, mb=mb)


def custom(*windows, **caps):
    return tp.validate(dict(tp.ALWAYS, windows=list(windows), **caps))


class WindowTests(unittest.TestCase):
    def test_overnight_window_belongs_to_its_start_day(self):
        pol = custom(window(days=[4]))  # Friday 22:00 → Saturday 06:00
        friday_late = dt.datetime(2026, 12, 11, 23, 0, tzinfo=AMS)
        saturday_early = dt.datetime(2026, 12, 12, 5, 59, tzinfo=AMS)
        saturday_late = dt.datetime(2026, 12, 12, 23, 0, tzinfo=AMS)
        self.assertEqual(tp.active_window(pol, "download", friday_late)[2], friday_late.date())
        self.assertEqual(tp.active_window(pol, "download", saturday_early)[2], friday_late.date())
        self.assertIsNone(tp.active_window(pol, "download", saturday_late))

    def test_wall_clock_survives_daylight_saving(self):
        pol = custom(window(start="22:00", end="23:00"))
        summer = dt.datetime(2027, 7, 1, 22, 30, tzinfo=AMS)
        winter = dt.datetime(2027, 1, 1, 22, 30, tzinfo=AMS)
        self.assertIsNotNone(tp.active_window(pol, "download", summer))
        self.assertIsNotNone(tp.active_window(pol, "download", winter))

    def test_install_and_download_are_separate(self):
        pol = custom(window(start="00:00", end="24:00"), window("install", days=[6], start="02:00", end="04:00"))
        monday_3am = dt.datetime(2026, 12, 7, 3, 0, tzinfo=AMS)
        sunday_3am = dt.datetime(2026, 12, 13, 3, 0, tzinfo=AMS)
        self.assertIsNone(tp.active_window(pol, "install", monday_3am))
        self.assertIsNotNone(tp.active_window(pol, "install", sunday_3am))
        self.assertIsNotNone(tp.active_window(pol, "download", monday_3am))

    def test_always_profile_is_default(self):
        self.assertIs(tp.effective(None, {}), tp.ALWAYS)
        self.assertIs(tp.effective({"profile": "missing"}, {}), tp.ALWAYS)

    def test_percent_rates_use_capacity(self):
        w = window(rate=30, unit="%")
        self.assertEqual(tp.rate_kbit(w, 150_000), 45_000)
        self.assertEqual(tp.rate_kbit(w, 0), 1000)  # unknown capacity: start low and measure
        self.assertEqual(tp.rate_kbit(window(rate=512), 0), 512)

    def test_invalid_policies_rejected(self):
        for bad in (
            window(start="10:00", end="10:00"),
            window(days=[]),
            window(rate=150, unit="%"),
            window(start="25:00"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                custom(bad)
        with self.assertRaises(ValueError):
            custom(window(), billing_day=31)


class CapTests(unittest.TestCase):
    def test_month_starts_on_billing_day(self):
        self.assertEqual(tp.month_start(dt.datetime(2026, 12, 14, tzinfo=AMS), 15), dt.date(2026, 11, 15))
        self.assertEqual(tp.month_start(dt.datetime(2026, 12, 15, tzinfo=AMS), 15), dt.date(2026, 12, 15))
        self.assertEqual(tp.month_start(dt.datetime(2027, 1, 3, tzinfo=AMS), 15), dt.date(2026, 12, 15))

    def test_caps_stop_at_ninety_percent_including_overhead(self):
        pol = custom(window(start="00:00", end="24:00"), mb_day=10)
        now = dt.datetime(2026, 12, 8, 12, 0, tzinfo=AMS)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.sqlite3"
            self.assertTrue(tp.reserve(db, "fp", pol, 8_000_000, now))  # 8.32 MB charged
            self.assertFalse(tp.reserve(db, "fp", pol, 1_000_000, now))  # would pass 9 MB
            self.assertTrue(tp.reserve(db, "fp", pol, 500_000, now))
            tomorrow = now + dt.timedelta(days=1)
            self.assertTrue(tp.reserve(db, "fp", pol, 8_000_000, tomorrow))
            self.assertEqual(tp.usage(db, "fp")["day"]["period"], "2026-12-09")

    def test_per_window_volume(self):
        pol = custom(window(mb=1))
        now = dt.datetime(2026, 12, 8, 23, 0, tzinfo=AMS)
        win = tp.active_window(pol, "download", now)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.sqlite3"
            self.assertTrue(tp.reserve(db, "fp", pol, 800_000, now, win))
            self.assertFalse(tp.reserve(db, "fp", pol, 200_000, now, win))


class ConversionTests(unittest.TestCase):
    def test_schema1_policy_keeps_rate_window_and_caps(self):
        old = dict(windows=["21:00-05:00"], kbit_s=256, mb_hour=0, mb_day=500, mb_week=1000)
        new = tp.effective(old, {})
        self.assertEqual(new["windows"][0]["start"], "21:00")
        self.assertEqual(new["windows"][0]["rate"], 256)
        self.assertEqual(new["windows"][1]["type"], "install")
        self.assertEqual((new["mb_day"], new["mb_month"]), (500, 4000))


class SenderAdmissionTests(unittest.TestCase):
    def test_chunk_admission_with_settings_file_does_not_deadlock(self):
        # 0.7.0-0.7.7: settings() (which takes LOCK) ran while LOCK was held. With settings.json present
        # the first chunk request hung forever and every later request waited behind it.
        import threading

        import policy_server as ps

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "settings.json").write_text('{"max_transfers": 1}')
            result = []
            with unittest.mock.patch.object(ps, "ROOT", root), unittest.mock.patch.object(ps, "ACTIVE", set()):
                worker = threading.Thread(target=lambda: result.extend([ps.admit("a"), ps.admit("a"), ps.admit("b")]))
                worker.start()
                worker.join(5)
                self.assertFalse(worker.is_alive(), "admit() deadlocked on LOCK")
        self.assertEqual(result, [True, False, False])  # registered; already active; no free slot

    def test_served_chunks_record_throttled_progress(self):
        # 0.7.0-0.7.8: only a client "progress" report wrote progress.json and the Rust client sends
        # none, so the UI showed 0% for the whole download.
        import json

        import policy_server as ps

        m = dict(chunks=["x"] * 10, chunk_bytes=100, size=950)
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp)
            path = receipts / "fp-mid.progress.json"
            with unittest.mock.patch.object(ps, "RECEIPTS", receipts), unittest.mock.patch.object(
                ps, "PROGRESS_AT", {}
            ):
                ps.record_progress("fp", "mid", m, 2)
                self.assertEqual(json.loads(path.read_text())["done"], 300)
                ps.record_progress("fp", "mid", m, 3)  # within 5 s: not rewritten
                self.assertEqual(json.loads(path.read_text())["done"], 300)
                ps.record_progress("fp", "mid", m, 9)  # last chunk always written, capped at the size
                self.assertEqual(
                    json.loads(path.read_text()), dict(done=950, total=950, at=json.loads(path.read_text())["at"])
                )


if __name__ == "__main__":
    unittest.main()
