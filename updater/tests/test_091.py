"""0.9.1: fixes from a field upgrade (26.08.0 -> 26.12.0)."""

import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "scripts"))
import application  # noqa: E402


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@unittest.skipUnless(shutil.which("rsync"), "rsync is required")
class StaleTemplateTests(unittest.TestCase):
    """rsync adds and refreshes files but never deletes: templates the target no longer ships must go,
    or the migration's template inventory check stops the upgrade after Malcolm has been stopped."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.new_root = Path(tmp.name) / "Malcolm", Path(tmp.name) / "release/Malcolm"
        write(self.root / "config/arkime.env.example", "OLD=1\n")
        write(self.root / "config/redis.env.example", "REDIS=1\n")  # dropped by the target release
        write(self.root / "config/arkime.env", "OLD=local\n")
        write(self.root / "config/redis.env", "REDIS=local\n")  # a setting: never removed by the updater
        write(self.root / "docker-compose.yml", "services: {}\n")
        write(self.new_root / "config/arkime.env.example", "NEW=1\n")
        write(self.new_root / "config/valkey.env.example", "VALKEY=1\n")
        write(self.new_root / "docker-compose.yml", "services: {}\n")

    def install(self):
        with redirect_stdout(io.StringIO()) as out:
            application.install_application(self.new_root, self.root, "26.12.0", "malcolm")
        return out.getvalue()

    def test_templates_match_the_target_release_and_settings_stay(self):
        output = self.install()
        templates = sorted(p.name for p in (self.root / "config").glob("*.env.example"))
        self.assertEqual(templates, ["arkime.env.example", "valkey.env.example"])
        self.assertEqual((self.root / "config/arkime.env.example").read_text(), "NEW=1\n")
        self.assertEqual((self.root / "config/arkime.env").read_text(), "OLD=local\n")
        self.assertEqual((self.root / "config/redis.env").read_text(), "REDIS=local\n")
        self.assertIn("Removed template config/redis.env.example (not in the target release)", output)

    def test_nothing_is_removed_when_the_target_ships_every_template(self):
        write(self.new_root / "config/redis.env.example", "REDIS=2\n")
        output = self.install()
        self.assertTrue((self.root / "config/redis.env.example").is_file())
        self.assertNotIn("Removed template", output)


class ComposeFileTests(unittest.TestCase):
    """Malcolm's scripts pass -f docker-compose.yml, so Compose ignores docker-compose.override.yml.
    The updater did not, and saw an image pinned in an override that Malcolm itself never used."""

    def test_the_command_names_only_the_main_compose_file(self):
        self.assertEqual(
            application.compose("hedgehog"), ["docker", "compose", "--profile", "hedgehog", "-f", "docker-compose.yml"]
        )

    def test_modules_use_the_shared_command(self):
        # Every Compose call for Malcolm's stack goes through application.compose.
        scripts = HERE / "scripts"
        for path in sorted(scripts.glob("*.py")):
            text = path.read_text()
            for quote in ('"', "'"):
                needle = f"[{quote}docker{quote}, {quote}compose{quote}, {quote}--profile{quote}"
                with self.subTest(module=path.name):
                    self.assertEqual(text.count(needle), 1 if path.name == "application.py" and quote == '"' else 0)

    @unittest.skipUnless(shutil.which("docker"), "docker is required")
    def test_an_override_file_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root / "docker-compose.yml", "services:\n  api:\n    image: example/api:26.12.0\n")
            write(root / "docker-compose.override.yml", "services:\n  api:\n    image: example/api:26.08.0\n")
            result = subprocess.run(
                [*application.compose("malcolm"), "config", "--images"],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode and "Cannot connect" in result.stderr:
                self.skipTest("docker daemon not reachable")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ["example/api:26.12.0"])


class OverrideNoticeTests(unittest.TestCase):
    """Preparation names an override file while Malcolm still runs, so nobody relies on it."""

    def test_an_override_file_is_named_as_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root / "docker-compose.yml", "services: {}\n")
            with redirect_stdout(io.StringIO()) as out:
                application.report_override_files(root)
            self.assertEqual(out.getvalue(), "")
            write(root / "docker-compose.override.yml", "services: {}\n")
            with redirect_stdout(io.StringIO()) as out:
                application.report_override_files(root)
            self.assertIn("docker-compose.override.yml is not read", out.getvalue())


if __name__ == "__main__":
    unittest.main()
