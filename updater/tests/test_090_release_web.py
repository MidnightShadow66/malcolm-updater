"""Characterisation tests for release_web.action, the commands not pinned elsewhere (0.9.0, part C6).

test_072_management, test_pull_agent and test_090 cover grants, combined approvals, installation jobs,
revocation and the disk checks. These pin the remaining commands before action is split up.
"""

import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_090 import Fleet  # noqa: E402
import access  # noqa: E402
import groups  # noqa: E402
import onboard  # noqa: E402
import overview  # noqa: E402
import release_web  # noqa: E402


class ReleaseWebTests(Fleet):
    def setUp(self):
        super().setUp()
        self.reconcile = MagicMock()
        self.start(patch.object(access, "reconcile", self.reconcile))

    def test_targets_lists_releases_and_each_approved_manifest(self):
        self.join("hh1")
        self.join("hh2")
        release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=1))
        result = release_web.action("targets", {})
        self.assertEqual(result, dict(releases={self.mid: "26.09.0"}, sensors=dict(hh1=self.mid, hh2="")))

    def test_enrollment_commands_go_to_onboard_and_update_the_firewall(self):
        for name, value in (("preview", dict(sensor="hh9")), ("approve", dict(sensor="hh9")),
                            ("approve_pending", dict(sensor="hh8")), ("reject_pending", dict(rejected=True))):  # fmt: skip
            self.start(patch.object(onboard, name, MagicMock(return_value=value)))
        self.assertEqual(release_web.action("sensor-preview", dict(code="C")), dict(sensor="hh9"))
        self.reconcile.assert_not_called()
        release_web.action("sensor-enroll", dict(code="C", allow_from=""))
        onboard.approve.assert_called_once_with("C", None)
        release_web.action("pending-approve", dict(id="r1", allow_from="192.0.2.9"))
        onboard.approve_pending.assert_called_once_with("r1", "192.0.2.9")
        self.assertEqual(release_web.action("pending-reject", dict(id="r2")), dict(rejected=True))
        self.assertEqual(self.reconcile.call_count, 2)

    def test_sensor_address(self):
        fp = self.join("hh1", agent=False)
        result = release_web.action("sensor-address", dict(sensor="hh1", address="192.0.2.6"))
        self.assertEqual(result, dict(sensor="hh1", address="192.0.2.6"))
        stored = json.loads((self.catalog / "agents" / (fp + ".json")).read_text())
        self.assertEqual(stored, dict(sensor="hh1", address="192.0.2.6"))
        self.reconcile.assert_called_once()
        with self.assertRaises(ValueError):
            release_web.action("sensor-address", dict(sensor="hh1", address="192.0.2.0/24"))
        with self.assertRaisesRegex(ValueError, "Unknown Hedgehog"):
            release_web.action("sensor-address", dict(sensor="hh9", address="192.0.2.6"))

    def test_remove_archives_the_certificate_and_keeps_a_started_job(self):
        fp = self.join("hh1")
        release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=1))
        decisions = self.catalog / "installation-decisions"
        decisions.mkdir(exist_ok=True)
        job = decisions / f"{fp}-{self.mid}.job"
        job.write_text("{}")
        (self.host / "receipts" / f"{fp}-{self.mid}.job.json").write_text(json.dumps(dict(result="started")))
        forget = MagicMock()
        self.start(patch.object(groups, "forget", forget))
        self.assertEqual(release_web.action("sensor-remove", dict(sensor="hh1")), dict(sensor="hh1"))
        self.assertFalse((self.host / "sensors/hh1.pem").exists())
        self.assertFalse((self.catalog / "agents" / (fp + ".json")).exists())
        self.assertFalse((self.catalog / "approvals" / (fp + ".json")).exists())
        self.assertTrue(job.exists())  # binding for work already started
        [archive] = (self.host / "private/revoked").iterdir()
        # Pins existing behaviour, not a requirement: the approval and the agent record share the name
        # <fp>.json and the archive keeps the last one moved (SECURITY_REVIEW.md S4).
        self.assertEqual(sorted(p.name for p in archive.iterdir()), sorted([fp + ".json", "hh1.pem"]))
        forget.assert_called_once_with(fp)
        self.reconcile.assert_called_once()

    def test_installation_for_a_sensor_without_pull_agent_writes_one_decision(self):
        fp = self.join("hh1", agent=False)
        release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=1))
        with self.assertRaises(OSError):  # no receipt yet
            release_web.action("release-install", dict(sensor="hh1", manifest=self.mid))
        self.confirm("hh1")
        self.assertEqual(release_web.action("release-install", dict(sensor="hh1", manifest=self.mid)), {})
        path = self.catalog / "installation-decisions" / f"{fp}-{self.mid}.json"
        first = json.loads(path.read_text())
        self.assertEqual({k: first[k] for k in ("manifest", "sensor", "fingerprint", "installation_approved_by")},
                         dict(manifest=self.mid, sensor="hh1", fingerprint=fp, installation_approved_by="updater-admin"))  # fmt: skip
        time.sleep(1.1)
        release_web.action("release-install", dict(sensor="hh1", manifest=self.mid))
        self.assertEqual(json.loads(path.read_text()), first)  # written once

    def test_receipt_must_match_the_approval(self):
        fp = self.join("hh1", agent=False)
        release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=1))
        self.confirm("hh1")
        receipt = self.host / "receipts" / f"{fp}-{self.mid}.json"
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), sha256="0" * 64)))
        with self.assertRaisesRegex(ValueError, "Receipt does not match approval"):
            release_web.action("release-install", dict(sensor="hh1", manifest=self.mid))

    def test_only_hedgehog_releases_and_known_manifests(self):
        self.join("hh1")
        releases = [(mid, dict(m, product="malcolm")) for mid, m in overview.menu.releases()]
        with patch.object(overview.menu, "releases", return_value=releases):
            with self.assertRaisesRegex(ValueError, "Invalid target"):
                release_web.action("release-grant", dict(sensor="hh1", manifest=self.mid, hours=1))
        result = release_web.action("release-grant", dict(sensors=["hh1"], manifest="f" * 64, hours=1))
        self.assertEqual(result, dict(done=[], skipped=[dict(sensor="hh1", reason="'" + "f" * 64 + "'")]))

    def test_bulk_takes_at_most_1000_names(self):
        result = release_web.action("sensor-revoke", dict(sensors=[f"hh{i}" for i in range(1005)]))
        self.assertEqual(len(result["skipped"]), 1000)
        self.assertEqual(result["skipped"][0], dict(sensor="hh0", reason="Unknown Hedgehog"))


if __name__ == "__main__":
    unittest.main()
