"""0.7.15: the link type (icon) belongs to a transfer profile; a still-joining Hedgehog can be updated."""

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import settings_web  # noqa: E402
import transfer_policy as policy  # noqa: E402


class ProfileLinkTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.catalog = Path(scratch.name)
        (self.catalog / "policies").mkdir()
        patcher = patch.object(settings_web, "CATALOG", self.catalog)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_builtin_profiles_carry_their_link_type(self):
        found = settings_web.profiles()
        self.assertEqual(found["4G/5G"]["link"], "4G/5G")
        self.assertEqual(found["Satellite"]["link"], "Satellite")
        self.assertNotIn("link", found["Always"])

    def test_profile_keeps_its_link_type_a_hedgehog_policy_does_not(self):
        body = dict(policy.ALWAYS, link="Radio link")
        settings_web.save_profile("Remote", body)
        self.assertEqual(settings_web.profiles()["Remote"]["link"], "Radio link")
        settings_web.save_profile("Satellite", dict(policy.BUILTIN["Satellite"], link=""))
        self.assertEqual(settings_web.profiles()["Satellite"]["link"], "")  # "no icon" is kept
        settings_web.assign(["a" * 64], body)  # custom windows and limits for one Hedgehog
        stored = json.loads((self.catalog / "policies" / ("a" * 64 + ".json")).read_text())
        self.assertNotIn("link", stored)
        with self.assertRaisesRegex(ValueError, "Unknown link type"):
            settings_web.save_profile("Remote", dict(policy.ALWAYS, link="Carrier pigeon"))

    def test_override_saved_before_0715_keeps_the_builtin_icon(self):
        (self.catalog / "profiles").mkdir()
        old = dict(policy.ALWAYS, capacity_kbit=50_000)  # no "link": written by 0.7.3-0.7.14
        (self.catalog / "profiles" / policy.profile_file("4G/5G")).write_text(json.dumps(old))
        self.assertEqual(settings_web.profiles()["4G/5G"]["link"], "4G/5G")
        self.assertEqual(settings_web.profiles()["4G/5G"]["capacity_kbit"], 50_000)

    def test_every_link_type_has_an_icon_and_the_per_hedgehog_link_is_gone(self):
        script = (HERE / "web" / "app.js").read_text()
        block = script[script.index("const LINK_ICONS={") : script.index("};", script.index("const LINK_ICONS={"))]
        self.assertEqual(tuple(re.findall(r'^\s+"([^"]+)":\[', block, re.M)), policy.LINK_TYPES)
        for path in ("scripts/webserver.py", "scripts/webbridge.py", "web/app.js"):
            self.assertNotIn("link-assign", (HERE / path).read_text())
        self.assertIn('"links.json"', (HERE / "scripts" / "setup.py").read_text())  # 0.7.14 file removed


class StillJoiningTests(unittest.TestCase):
    def test_installer_updates_a_hedgehog_that_is_still_joining(self):
        text = (HERE / "install-run.sh.in").read_text()
        pending = text.index("client/private/enrollment.json")
        refuse = text.index("has not joined Malcolm yet")
        self.assertLess(pending, refuse)  # checked before the refusal, so no new --join is asked for
        self.assertIn("still joining", text)


if __name__ == "__main__":
    unittest.main()
