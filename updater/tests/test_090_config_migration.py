"""Characterisation tests for config_migration.plan_model and validate_actions (0.9.0, part C6).

plan_model: for every source and target release in the upstream fixtures, both profiles and both native
semantics, the plan it gives today (expected files, snapshots, events, absent files, passes) is pinned by a
SHA-256 of its canonical JSON in fixtures/migration-plans-0.9.0.json. validate_actions: every refusal and
its message.
"""

import hashlib
import json
from pathlib import Path
import sys
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "scripts"))
import config_migration as migration  # noqa: E402

FIXTURES = BASE / "tests/fixtures/upstream"
VERSIONS = ("26.06.1", "26.07.0", "26.08.0", "26.09.0", "26.10.0")


def env_files(version):
    folder = FIXTURES / ("v" + version) / "config"
    return {f'config/{p.name.removesuffix(".example")}': migration.parse_env(p.read_text(), p.name) for p in folder.glob("*.env.example")}  # fmt: skip


def plans():
    """{"source>target/profile/semantics": sha256 of the plan} for every pair in the fixtures."""
    result = {}
    for t, target in enumerate(VERSIONS):
        templates = env_files(target)
        actions = migration.parse_rules((FIXTURES / ("v" + target) / "config/env-var-actions.yml").read_text())
        for source in VERSIONS[: t + 1]:
            for profile in ("malcolm", "hedgehog"):
                original = env_files(source)
                original["config/process.env"]["MALCOLM_PROFILE"] = profile
                for semantics in ("26.10", "26.06-26.09"):
                    key = f"{source}>{target}/{profile}/{semantics}"
                    try:
                        plan = migration.plan_model(original, templates, actions, native_semantics=semantics)
                        text = json.dumps(plan, sort_keys=True)
                    except migration.MigrationError as exc:
                        text = "MigrationError: " + str(exc)
                    result[key] = hashlib.sha256(text.encode()).hexdigest()
    return result


class PlanModelTests(unittest.TestCase):
    def test_plans_for_every_fixture_pair(self):
        expected = json.loads((BASE / "tests/fixtures/migration-plans-0.9.0.json").read_text())
        self.assertEqual(plans(), expected)


class ValidateActionsTests(unittest.TestCase):
    def test_every_refusal(self):
        copy = lambda rule: {"copied_environment_variables": {"a": {"b": {"KEY": rule}}}}  # noqa: E731
        cases = (
            ([], "Unknown migration schema"),
            ({"unknown": {}}, "Unknown migration schema"),
            ({"relocated_files": []}, "Invalid migration section: relocated_files"),
            ({"relocated_files": {"a": []}}, "Empty relocation destination list"),
            ({"relocated_files": {"a": "a/b"}}, "Overlapping relocation paths"),
            ({"relocated_files": {"../a": "b"}}, ""),
            ({"renamed_environment_variable_files": {"a": "B C"}}, "Invalid ENV filename"),
            ({"removed_environment_variables": {"a": "KEY"}}, "Invalid variable removal rule"),
            ({"removed_environment_variables": {"a": ["bad key"]}}, "Invalid variable removal rule"),
            ({"copied_environment_variables": {"a": []}}, "Invalid variable copy section"),
            ({"copied_environment_variables": {"a": {"b": []}}}, "Invalid variable copy rule"),
            ({"copied_environment_variables": {"a": {"b": {"bad key": "KEY"}}}}, "Invalid destination variable name"),
            (copy("bad key"), "Invalid source variable name"),
            (copy({"bad key": {}}), "Invalid value mapping"),
            (copy({"KEY": []}), "Invalid value mapping"),
            (copy({"KEY": {"a": None}}), "Unsupported value type"),
            (copy({"KEY": {1: "a", "1": "b"}}), "Ambiguous value mapping"),
            (copy({"KEY": {"a": "${X}"}}), "Unsupported interpolated or multiline mapping"),
            (copy({"KEY": {"a": "x\ny"}}), "Unsupported interpolated or multiline mapping"),
            (copy(["KEY"]), "Unknown variable copy rule"),
            (copy({"KEY": {}, "OTHER": {}}), "Unknown variable copy rule"),
        )
        for actions, message in cases:
            with self.subTest(actions=actions), self.assertRaisesRegex(migration.MigrationError, message):
                migration.validate_actions(actions)

    def test_valid_rules_are_returned_unchanged(self):
        actions = {
            "relocated_files": {"a": ["b", "c/d"]},
            "renamed_environment_variable_files": {"new": "old"},
            "removed_environment_variables": {"a": ["KEY"]},
            "copied_environment_variables": {"a": {"b": {"KEY": "SRC", "MAPPED": {"SRC": {"true": 1, False: "x"}}}}},
        }
        self.assertIs(migration.validate_actions(actions), actions)


if __name__ == "__main__":
    unittest.main()
