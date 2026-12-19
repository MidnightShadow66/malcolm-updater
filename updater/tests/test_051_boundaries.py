"""Boundary cases found during final integration review."""

import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import application
import config_migration as migration


class AuditBoundaries(unittest.TestCase):
    def test_root_dotenv_is_part_of_unchanged_original_inventory(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / 'live'
            (root / 'config').mkdir(parents=True)
            files = {'.env': b'SITE_SETTING=preserved\n', 'config/process.env': b'MALCOLM_PROFILE=malcolm\n'}
            backup = Path(name) / 'backup.tar.gz'
            with tarfile.open(backup, 'w:gz') as archive:
                for relative, data in files.items():
                    (root / relative).write_bytes(data)
                    member = tarfile.TarInfo(relative)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            application.assert_original_env(root, backup)
            (root / '.env').write_text('SITE_SETTING=changed\n')
            with self.assertRaises(application.Abort):
                application.assert_original_env(root, backup)

    def test_oversized_private_plan_is_not_written(self):
        with tempfile.TemporaryDirectory() as name, patch.object(migration, 'MAX_CONFIG', 20):
            directory = Path(name)
            with self.assertRaises(migration.MigrationError):
                migration.save_plan(directory, {'schema': 2, 'expected': {'VALUE': 'synthetic'}})
            self.assertEqual(list(directory.iterdir()), [])

    def test_required_compose_env_must_be_audited(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            compose = root / 'docker-compose.yml'
            expected = {'config/a.env': {'VALUE': 'synthetic'}}
            for entry in ('/external/secret.env', './config/missing.env'):
                compose.write_text(f'services:\n  api:\n    env_file: ["{entry}"]\n')
                with self.assertRaises(migration.MigrationError):
                    migration.validate_compose_env_sources(root, expected)
            compose.write_text('services:\n  api:\n    env_file: ["./config/a.env"]\n')
            migration.validate_compose_env_sources(root, expected)

    def test_raw_env_format_is_not_silently_parsed_as_dotenv(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / 'docker-compose.yml').write_text(
                'services:\n  api:\n    env_file:\n      - path: ./config/a.env\n        format: raw\n'
            )
            with self.assertRaises(migration.MigrationError):
                migration.validate_compose_env_sources(root, {'config/a.env': {'VALUE': 'synthetic'}})


if __name__ == '__main__':
    unittest.main()
