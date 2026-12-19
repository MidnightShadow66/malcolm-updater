# Quality baseline (0.9.0, part C3)

Measured on `dev-0.9.0` after the part B features (commit fc7ef0f) and before any clean-up. Scope:
`updater/scripts`, `updater/source/scripts`, `tools/package.py`, `tools/package-compatibility.py`,
the shell scripts and the Rust client. The Malcolm upstream copies under `updater/tests/fixtures/` are
excluded: they are test inputs, not updater code.

## Tools

| Tool | Version | How it was run |
|---|---|---|
| Black | 24.10.0 | `--check --line-length 120 --skip-string-normalization` (tools/check.sh) |
| ruff | 0.17.7 | default rules; also `--select ALL` minus style-only families (D, ANN, COM, Q, E501, T201, INP, PTH, FBT, EM, TRY003) |
| mypy | 2.4.1 | `--ignore-missing-imports --follow-imports=silent`, per module in `updater/scripts` |
| pylint | 4.2.0 | errors and warnings only (`--disable=all --enable=E,W`) |
| bandit | 1.9.4 | `-r` over the Python scope |
| vulture | 2.16 | `--min-confidence 60` |
| radon | 6.0.1 | `cc` (complexity) and `mi` (maintainability) |
| pytest-cov | 7.1.0 | `updater/tests`, coverage of `scripts` and `source/scripts` |
| pip-audit | 2.10.1 | the two third-party Python packages, at the versions on the build host |
| shellcheck | 0.11.0 | install, uninstall, run-header, tools and acceptance-test scripts |
| cargo fmt / clippy | rustfmt 1.8.0, clippy 0.1.93 | pinned rust 1.93.0 image plus the two components, `--locked --all-targets -D warnings` |

## Results

| Measure | Value |
|---|---|
| Tests (tools/check.sh) | 377 Python tests passed (5 skipped), 8 tool tests, all JS tests |
| Black | clean |
| ruff, default rules | 293 findings, of which 137 `C408` (`dict()` calls, the project's style) |
| ruff, broad selection | 1000 findings (top: 173 import-outside-top-level, 137 C408, 93 S603, 87 magic values, 60 S607) |
| ruff, real-defect families | 10 unused imports (F401), 1 unused variable (F841), 6 `type(x) ==` comparisons (E721), 9 raise-without-from (B904), 12 broad `except` (BLE001) |
| mypy | 18 errors: 10 missing annotations, 5 `Optional` access, 2 `functools.cache` attribute, 1 argument type |
| pylint E/W | 154 messages; 4 "possibly used before assignment" checked by hand: all four are guarded by the same condition (false positives) |
| bandit | 220 issues: 213 low (subprocess use), 7 medium (5 `urlopen` with fixed https URLs, 1 `exec` of Malcolm's own migration code, 1 bind to all interfaces in a test helper), 0 high |
| vulture | 29 candidates; 10 confirmed unused in `application.py` (no reference anywhere in the repository) |
| radon complexity | 520 blocks, average B (7.1); 15 blocks rated E or F, highest `webbridge.main` (101), `setup.main` (66), `release_status.inventory` (53), `release_web.action` (50) |
| radon maintainability | lowest: `application.py` and `config_migration.py` (C) |
| Coverage | 53 % of statements (8356; 3930 missed). Lowest: `privhelper.py` 33 %, `uninstall.py` 32 %, `access.py` 45 %, `application.py` 28 % |
| pip-audit | python-dotenv 1.0.1: PYSEC-2026-2270 (`set_key`/`unset_key` follow symlinks). The updater uses only `dotenv_values` and `parse_stream` (read-only): not affected. ruamel.yaml 0.17.21: none |
| shellcheck | 1 note: SC2317 in `install-run.sh.in` line 109, the archive marker after `exit 0` (intentional) |
| cargo fmt | clean |
| cargo clippy | clean with `-D warnings`; no `unsafe`; `unwrap` only in two test assertions |

Raw outputs are not committed; the commands above reproduce them.

## Characterisation tests added (part C4)

`updater/tests/test_090_characterisation.py` (commit f84e623) pins behaviour where coverage was thin:
the root helper over a real Unix socket (peer credentials, every failure answered and the helper keeps
serving, a non-socket path is never replaced, a root-owned configuration is required), per-operation
validation and the Hedgehog role, the firewall allow-list from enrolled sensors and enrollment windows,
signature rejection in `agent_wire.unseal`, and the uninstaller's continue-on-failure steps.

The other areas named in the assignment were already pinned and stay as they are: join and enrollment
(`test_0710`, `test_0715`, `test_pull_agent`), approvals and install jobs (`test_072_management`,
`test_pull_agent`, `test_090`), receipts and transfer windows and limits (`test_071_policy`,
`test_0715`–`test_0717`, `source/tests/transfer.py` with 0.7.16 and 0.7.17 clients), and the installer
(`test_052_installation`, `test_0711_install_run`).

Two current behaviours the tests made visible (not changed):

- `agent_wire.unseal` reports a wrong key or a changed payload as `subprocess.CalledProcessError`
  (openssl's exit), a malformed key or signature as `ValueError`. Both fail closed.
- The root helper refuses an unknown caller before reading its request; a caller that already sent
  data may see a connection reset instead of the JSON refusal.
