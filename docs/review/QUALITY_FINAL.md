# Quality after clean-up (0.9.0, part C8)

Measured on `dev-0.9.0` after the clean-up and the fixes from the independent review (commit b9d585f).
The second review round (CODE_REVIEW.md) changed only the test count; the other measures were not
repeated after it.
Same scope, tools, versions and options as `QUALITY_BASELINE.md` (measured at fc7ef0f), so the two can
be compared line by line. Raw outputs are not committed; the commands in the baseline reproduce them.

## Comparison

| Measure | Baseline (fc7ef0f) | Final (b9d585f) |
|---|---|---|
| Tests (tools/check.sh) | 377 Python (5 skipped), 8 tool tests, JS | 447 Python (5 skipped), 8 tool tests, JS; 452 after the second review round |
| Transfer tests (0.7.16 and current clients) | 33 OK | 33 OK |
| cargo fmt / clippy `-D warnings` / cargo test | clean / clean / 2 passed | clean / clean / 2 passed |
| Black 24.10.0 | clean | clean |
| ruff, default rules | 293 | 267 |
| ruff, broad selection | 1000 | 953 |
| Unused imports (F401) / unused variables (F841) | 10 / 1 | 0 / 0 |
| `type(x) ==` comparisons (E721) | 6 | 0 |
| raise without `from` (B904) / broad `except` (BLE001) | 9 / 12 | 8 / 11 |
| mypy | 18 | 14 |
| pylint E/W | 154 | 128 |
| bandit | 220 (213 low, 7 medium, 0 high) | 210 (203 low, 7 medium, 0 high) |
| vulture (60 %) | 29 | 17, all false positives (see below) |
| radon: blocks, average complexity | 520, B (7.1) | 549, B (6.5) |
| radon: blocks rated E or F | 15, highest 101 | 8, highest 38 |
| radon maintainability, rated C | `application.py`, `config_migration.py`, `fleet.py` (the baseline listed only the first two; `fleet.py` was C there too, unchanged since) | the same three |
| Coverage (pytest-cov) | 53 % (8356 statements) | 62 % (8063 statements) |
| shellcheck | 1 note (SC2317) | clean (SC2317 recorded with its reason) |
| pip-audit | python-dotenv PYSEC-2026-2270, not affected | unchanged (SECURITY_REVIEW.md S3) |

The five functions above complexity 40 were split, each after characterisation tests:
`webbridge.main` 101 → 19, `setup.main` 66 → 21, `release_status.inventory` 53 → 10,
`release_web.action` 50 → 16, `config_migration.plan_model` 44 → 10, `config_migration.validate_actions`
41 → 13. The eight left between 31 and 38 (`application.execute_local_update`,
`policy_server.serve_install`, `webserver.Handler.do_POST`, `sensor_agent.cycle`,
`registry_builder.build`, `fleet.main`, `overview.sensor_row`, `staging-menu.application_action`) are
below the threshold agreed for this round.

## What remains, and why

- **vulture (17):** HTTP handler hooks (`do_POST`, `do_HEAD`, `log_message`, `close_connection`,
  `daemon_threads`) called by the standard library; ruamel.yaml and tarfile attributes that are set
  for their effect; `kwargs` parameters in stand-ins that must match the signature of the functions
  they replace in `migration_native.py`; a variable named `unused`. None is dead code.
- **mypy (14):** missing annotations on module-level dicts, `Optional` access after module loading in
  `overview.py`, and the `functools.cache` attributes in `policy_server.py`. Correct at runtime;
  annotation-only changes were left out of scope.
- **pylint (128):** mostly style: unused arguments in dispatch handlers that share one signature (28),
  `subprocess.run` without `check` where the return code is read (27), file reads without
  `encoding=` (24; adding it could change behaviour under a non-UTF-8 locale), shadowed names (18).
- **Broad excepts (11):** each was reviewed (silent-failure review, step 8). They are cleanup or state
  updates followed by a re-raise, deliberate fail-closed fallbacks, or parsers whose messages may
  contain secrets. Where a cause was lost, it is now logged.
- **bandit medium (7):** reviewed in SECURITY_REVIEW.md S6.
- **Coverage gaps:** `privhelper`, `uninstall`, `access` improved through the characterisation tests;
  `application.py`, `policy_server.py`, `sensor_agent.py` remain under 50 % in unit tests, because
  they are exercised by the transfer tests (real processes) and by the acceptance tests rather than in-process.

## Test notes

- **Intermittent failure, existing:** `test_0417.test_unix_socket_and_authentication` sometimes fails
  with `BrokenPipeError`: in one of four full pytest runs, once in the check of every commit from
  v0.7.17 (at 17839e3; three reruns of that commit passed), and once in about fifteen `tools/check.sh`
  runs in the second review round. An earlier version of this report said it had always passed under
  `tools/check.sh`; that was wrong. The server answers a wrong `Origin` with 403 without reading the
  request body; a client still sending the body can then get EPIPE. The test and that server path are
  unchanged since 0.6.0. Not changed in 0.9.0; the fix of the test race is planned for 0.9.1.
- **Deliberate test changes:** `test_pull_agent` and `test_090_characterisation` expect the new
  `ValueError` from `agent_wire.unseal` (commit 8156637); `test_0418`'s stand-ins for subprocess
  results gained the `stderr` a real result always has (684a34d); the auto-install tests follow the new
  `step(menu, log)` interface and one UI caption at stage 3 (0f2c840). Each is explained in its commit.
- **Known gaps** (from the test-coverage review, not closed in this round): the job 13 gate is tested
  with a stand-in for `release_ready`, not against a real `release_status.py ready`; the `auto` and
  `held` fields of the Hedgehog list are tested in the UI, not in `sensors_web`. A deleted release
  under a combined approval was reported every minute until the approval ended (closed in the second
  round: it is now held with its reason).
