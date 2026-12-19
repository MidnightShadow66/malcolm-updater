# Refactor plan (0.9.0, part C5)

Based on `QUALITY_BASELINE.md` and the characterisation tests. Every item is one small commit with
clean-up only, run against the full test suite (tools/check.sh, the transfer tests with 0.7.16 and
0.7.17 clients, cargo test and clippy). Nothing below changes the protocol (ALPN `malcolm-updater/2` or
the 0.7.16 variant), the signed manifest or install-job formats, state files, configuration keys, CLI
arguments or the upgrade from 0.7.x. Auth, authorisation, root-helper boundaries, audit logging and
error messages stay as they are.

## Priority 1: verified dead code and unused names

1. **`application.py`: remove 11 unused definitions.** `normalize_version`, `create_manifest`,
   `compose_for_version`, `resolve_independent_compose_conflicts`, `plan_env_merge` (complexity 38),
   `env_values`, `migration_dependencies` (used only by `env_values`), `apply_env_merge`,
   `cleanup_after_upgrade`, `cleanup_before_load` and the constant `UA`. Checked: no reference
   anywhere in the repository (code, tests, tools, shell, systemd units), no `getattr` or string lookup.
   This also removes 3 of the 18 mypy errors. About 330 lines.
2. **Unused imports and variables.** 10 unused imports (F401) in `application.py`, `release_status.py`,
   `runtime_validation.py`, `storage_config.py`, `webserver.py`, `sensor_agent.py`,
   `tools/package-compatibility.py`; 3 repeated imports (`migration_native.py`, `settings_web.py`,
   `staging-menu.py`); unused variables in `webbridge.py`, `onboard.py`, `access.py` and
   `privhelper.py` (`pid`, `gid` of SO_PEERCRED become `_`). Each import checked against test patches
   (for example `test_0710` patches `privileges.priv_call`, not the import in `sensor_agent.py`).

## Priority 2: small correctness and clarity fixes, behaviour unchanged

3. **`type(x) != int` → `type(x) is not int`** (E721) in `release_web.py`, `policy_server.py`,
   `registry_builder.py`, `compose_merge.py`. Identical behaviour (it still rejects `bool`), only the
   idiomatic operator. Not `isinstance`, which would start accepting `True` as a number.
4. **Header version (app.js:19), as you asked.** app.js reads the updater version from the header text
   `updater X`, and that text is maintained by hand per release; nothing checks it against
   `updater/VERSION`, while the *Add Hedgehog* command builds the installer file name from it.
   Proposal: keep the reading as it is (no runtime change) and add a test that the header version
   equals `updater/VERSION`, so a release with a stale header fails check.sh. Alternative, more
   invasive: let webserver.py fill the version in when serving index.html.
5. **shellcheck SC2317** in `install-run.sh.in`: record the reason (archive payload after `exit 0`)
   with a `# shellcheck disable=SC2317` line, if the packager's marker search allows it; otherwise
   document it in QUALITY_FINAL.md.

## Priority 3: on the list, not in this round

These need more than clean-up or touch boundaries the assignment protects. I propose to leave them and
record them in REVIEW_SUMMARY.md:

- **Large functions**: `webbridge.main` (complexity 101), `setup.main` (66),
  `release_status.inventory` (53), `release_web.action` (50). Splitting the command dispatch is
  possible but touches authorisation and audit paths at once; better as its own reviewed change.
- **`agent_wire.unseal` error type**: a wrong signature surfaces as `CalledProcessError`. Converting
  it to `ValueError("signature verification failed")` would give a clearer journal line, but changes
  an error path of the agent; fails closed today.
- **Legacy copies in `updater/source/scripts`** (catalog, staging-menu, preflight from 0.4.18): still
  used by the transfer tests; not deployed. Removing them means rewriting those tests.
- **Style-only findings** (137 `dict()` calls, imports inside functions, magic numbers, 24 file reads
  without `encoding=`): the project's style or deliberate (lazy imports keep root-run tools small);
  adding `encoding=` could change behaviour under a non-UTF-8 locale.
- **mypy `Optional` access** in `overview.py` (module loading) and the `functools.cache` attributes in
  `policy_server.py`: correct at runtime; annotations only.
- **python-dotenv advisory**: not affected (read-only use); the version comes from the distribution.

## Order and checks

1 → 2 → 3 → 4 → 5, one commit each. After each commit: Black on changed lines only, tools/check.sh,
vulture/ruff/mypy re-run on the touched files. After the last: transfer tests, cargo test and clippy,
then part C7 (independent review of `git diff v0.7.17..dev-0.9.0`) and C8 (reports).

## Extended at approval

The approval added: splitting every function above complexity 40 after characterisation tests (one per
commit), removing the legacy copies that nothing uses, a silent-failure and a comment review of the whole
codebase, and the `ValueError` from `agent_wire.unseal`. These moved out of priority 3; the outcome is in
REVIEW_SUMMARY.md and QUALITY_FINAL.md.
