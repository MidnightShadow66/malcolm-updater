"""Characterisation test for release_status.inventory (0.9.0, part C6, before splitting it up).

One scenario reaches every branch: an installation report whose busy phase replaces INSTALLING, separate
runtime and recovery reports (only known keys kept), a reviewed audit for a normal and for a recovery
installation, the retry flag, compression progress from a partial archive, a corrupt report, and folders
that are skipped (not a version, a symbolic link). The rows it gives today, idle and while a job runs, are
in fixtures/release-inventory-0.9.0.json.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import audit_review  # noqa: E402
import release_status  # noqa: E402


def build(root):
    """Four release folders that exercise every branch of release_status.inventory."""
    m = root / '26.10.0' / 'malcolm'
    m.mkdir(parents=True)
    (m / 'release-status.json').write_text(
        json.dumps(dict(state='INSTALLING', started=100, updated=160, done=5, total=9))
    )
    (m / 'installation-report.json').write_text(
        json.dumps(
            dict(
                phase='VERIFYING SERVICES',
                healthy=3,
                total=9,
                elapsed_seconds=40,
                timeout_seconds=900,
                probes=[1],
                services=[2],
                audit='/x/audit-1',
                plan_id='p1',
                migration_verified=True,
                extra='dropped',
            )
        )
    )
    (m / 'audit-1').mkdir()
    (m / 'audit-1' / 'migration-plan.json').write_text(
        json.dumps(dict(target_version='26.10.0', profile='malcolm', plan_id='p1'))
    )
    for name in ('runtime-verification.json', 'recovery-verification.json'):
        (m / name).write_text(json.dumps(dict(phase='VERIFIED', healthy=9, total=9, acceptance='ok', extra='dropped')))
    h = root / '26.10.0' / 'hedgehog'
    h.mkdir()
    (h / 'release-status.json').write_text(
        json.dumps(
            dict(state='COMPRESSING', started=100, updated=150, rate=7, compression='xz', input_bytes=10, other='x')
        )
    )
    (h / '.ghcr-a.part').write_bytes(b'12345')
    r = root / '26.09.0' / 'malcolm'
    r.mkdir(parents=True)
    (r / 'release-status.json').write_text(json.dumps(dict(state='INSTALLED', started=1, updated=2)))
    (r / 'installation-report.json').write_text(json.dumps(dict(phase='STARTUP TIMEOUT', migration_verified=True)))
    (r / 'audit-1').mkdir()
    (r / 'audit-1' / 'migration-plan.json').write_text(
        json.dumps(dict(target_version='26.09.0', profile='malcolm', plan_id='p2'))
    )
    (r / 'configuration-recovery.json').write_text(
        json.dumps(dict(schema=2, target='26.09.0', profile='malcolm', audit='/y/audit-1', plan_id='p2'))
    )
    b = root / '26.08.0' / 'malcolm'
    b.mkdir(parents=True)
    (b / 'installation-report.json').write_text('not json')
    (root / 'notes').mkdir()
    os.symlink(root / '26.09.0', root / '26.11.0')


class InventoryTests(unittest.TestCase):
    def test_rows_idle_and_while_a_job_runs(self):
        expected = json.loads((HERE / "tests/fixtures/release-inventory-0.9.0.json").read_text())
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            build(root)
            with patch.object(release_status, "cache_root", return_value=root), patch.object(
                release_status.shutil, "disk_usage", return_value=types.SimpleNamespace(free=123)
            ), patch.object(release_status.time, "time", return_value=1000.0), patch.object(
                audit_review, "review_directory", lambda d: d / "audit-1"
            ), patch.object(
                audit_review, "read_text", lambda p: Path(p).read_text()
            ), patch.object(
                audit_review, "validate_public_plan", lambda plan: plan
            ):
                self.assertEqual(release_status.inventory(False), expected["idle"])
                self.assertEqual(release_status.inventory(True), expected["active"])

    def test_an_unreadable_recovery_file_keeps_the_review(self):
        # As before 0.9.0: the plan and audit stay viewable; only the coverage is withheld.
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            build(root)
            d = root / '26.09.0' / 'malcolm'
            (d / 'configuration-recovery.json').write_text('not json')
            with patch.object(audit_review, "review_directory", lambda d: d / "audit-1"), patch.object(
                audit_review, "read_text", lambda p: Path(p).read_text()
            ), patch.object(audit_review, "validate_public_plan", lambda plan: plan):
                self.assertEqual(release_status.reviewed(d, '26.09.0', 'malcolm', {}), (True, False, False))


if __name__ == "__main__":
    unittest.main()
