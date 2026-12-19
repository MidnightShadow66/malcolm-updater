# Code review (0.9.0, part C7)

Independent reviews of `git diff v0.7.17..dev-0.9.0`. Each reviewer got the code and the project's
constraints, not the author's conclusions, and was asked to verify every finding against the code. The
author then checked each finding again before acting on it.

| Review | Scope | Result |
|---|---|---|
| Feature review (code-reviewer) | Part B: Download & install, Prepare & install, user menu, name, tab order | 6 important, 3 nits; all in Download & install. Job 13, menu, name and tabs: nothing important |
| Clean-up review (code-reviewer) | Part C: every commit after fc7ef0f, old and new code side by side | 1 behaviour change in a refactor, 4 nits; the other commits verified as behaviour-preserving |
| Test-coverage review (pr-test-analyzer) | All tests added in 0.9.0 | 2 bugs confirmed with throw-away tests, 8 gaps rated |
| Silent-failure review | Whole codebase (Python, JS, Rust, shell) | 14 confirmed cases, the rest intentional (step 8 of C5) |
| Comment review (comment-analyzer) | Whole codebase | 10 inaccurate, 5 redundant, 25 missing intent comments (step 9 of C5) |
| Code Review skill (`/code-review`) | `v0.7.17..dev-0.9.0` after the fixes above | 3 important, 4 nits (second round, below) |
| Security review | `v0.7.17..dev-0.9.0`: trust boundaries, signing, locks, logging | No high or medium findings; 1 lock problem shared with the other reviews, 6 items to document (SECURITY_REVIEW S9–S13) |
| Architecture review | `v0.7.17..dev-0.9.0`: module structure, locks, duplication | 1 lock problem (the same), 8 structural notes |
| Simplification review | `v0.7.17..dev-0.9.0` | 9 suggestions, 6 applied |

## Findings and what was done

### Download & install (fixed in 0f2c840)

1. **Automatic retry after an outcome.** The record only listed jobs it had signed itself. A job the
   administrator signed during the approval (*Approve* or *Retry installation*), or one signed just
   before a crash or timeout of the minute task, was not in that list; after its outcome the next pass
   signed again. *Fix:* the record names the job that existed when the approval was given (`before`);
   an outcome of any later job ends the automatic path. A pending, unexpired job is never signed over.
   Found by both the feature and the test review; the test review reproduced it.
2. **Signing under a changed approval.** The approval was checked before the Hedgehog lock only. A plain
   *Approve download* (or a new approval) in between still got an installation signed, and the deleted
   record was written back. *Fix:* checked again under the lock. Reproduced by the test review.
3. **Fewer checks than manual approval.** The automatic path did not compare receipt and approval with
   the Hedgehog and release (the file name already bound them). *Fix:* the same `check_binding` as
   *Approve installation*.
4. **"Held" logged again** when the free space changed slightly (the reason contains the figures).
   *Fix:* logged once; the record keeps the current figures for the UI.
5. **A manual retry logged as automatic**, every minute, until the Hedgehog reported. Fixed with 1.
6. **No Revoke for a pending automatic installation** (stage 2). *Fix:* Revoke is offered there.
7. **One unreadable combined approval broke the whole Hedgehog list.** *Fix:* isolated per Hedgehog
   and logged.
8. *Nit:* at stage 3 the caption showed the stage-2 text; it now shows the station's own.
9. *Audit gap:* automatic events were written to the decision log after the whole pass; now as soon as
   each happens (`step(menu, log)`).

Every fix has a test; two of them were checked by mutation (reverting the fix makes the test fail).

### Clean-up

- **release_status (fixed in e0d27de):** the split of `inventory` returned "not reviewed" when only the
  recovery file was unreadable, which disabled *View plan* and the audit downloads. Restored; the new
  test was compared with the output of v0.7.17.
- **UI error text (accepted, documented):** the new log lines of step 8 go to stderr. For a successful
  call they reach the journal; when a bridge call fails, the web backend shows the tail of stderr, so
  such a line can now precede the error message in the UI. It only happens when a file was unreadable,
  and the error itself is unchanged. Accepted as useful context rather than adding a second channel.
- **Decision log key order (accepted, documented in 01b906d):** job starts and answers are written by
  `record()`; keys and values are the same, the order in the raw line differs, answers are now fsynced.
- **Nits (fixed in b9d585f):** TLS log wording, a 161-character docstring line, an ineffective patch in
  a test, a test comment that presented a pinned existing behaviour as a requirement.

## Second round: Code Review skill, security, architecture and simplification reviews

Run on the whole diff after the first build of 0.9.0 (fed3a9a). Every finding was checked against the
code before acting; the fixes each have a test that fails without them (checked by reverting the fix).

### Fixed

1. **Automatic installation held the bridge lock during network I/O** (important; Code Review skill,
   security and architecture reviews). Signing may download the current version's ZIP from GitHub
   (30 s timeout) while the global bridge lock was held; the UI waited for it, every minute while
   GitHub was unreachable. *Fix (f43f8d6):* `auto-install` runs outside the bridge lock with its own
   lock, and takes the manifest lock and then the Hedgehog lock, in the sender's order.
2. **Failures other than refusals were not held** (important; Code Review skill). A network error, a
   failed subprocess or a release deleted from the catalogue raised an error in the journal every
   minute and showed nothing in the list. *Fix (f43f8d6):* held with the reason, logged once; logged
   again when the reason changes, not when only the free space changes; Docker figures only for the
   disk problem. This also closes the test gap "deleted release reported every minute" of the first
   round.
3. **Unreadable combined approval broke the Hedgehog's row** (important; Code Review skill).
   `overview.sensor_row` read it without a guard. *Fix (661b03d):* the row keeps its download state,
   only the "& install" label is lost, and the reason goes to the journal.
4. **Prepare & install decision logged before the job started** (nit). If the environment repair or the
   tmux start failed, the log showed a decision that never ran. *Fix (f0242fb):* logged with the job
   start.
5. **Broad except in `prepare_and_install`** (nit). Every exception ended as a normal "stopped" line.
   *Fix (f0242fb):* only a step's exit code, a refused precondition or a file error is a normal stop;
   anything else is logged with its phase and then reported as an error.
6. **The same warning in the journal on every poll** (nit). *Fix (217be6c):* written once per command or
   periodic task, again when the text changes or after a clean run.

### Clean-up applied (separate commits, no change in behaviour)

- `copied_value` put back into `config_migration.apply_copies` as in 0.7.17 (fe403c4).
- `release_web.grant` renamed `approve_download`; it clashed with the `grant` variables (5c7603f).
- `run_action` reads `options.json` once (8f66258); one name for the job output in `status`
  (0b4f936); `journal_warnings` no longer returns its argument (b2342f0).
- Release tags such as "(0.9.0)" removed from new comments; the `sensors_web` docstring no longer
  claims that console and browser always agree (8e6c106). Two UI tests used that comment as an anchor;
  only the anchor text changed.
- A docstring states that decision-log lines written outside the bridge lock are single appends (f43f8d6).

### Not applied, with the reason

- Merging the three `if privileged:` blocks in `setup.main`, and named job lists in `app.js`: both are
  pinned word for word by existing tests (`test_0716.py`, `test_090_ui.js`); not worth changing those
  tests for a cosmetic gain.
- `load_image` host parameter: marginal.
- **Deferred to a later round (architecture):** lazy-import cycles `auto_install` ↔ `release_web` and
  `overview` → `auto_install` → `release_web`; the job state of a Hedgehog decoded in four places
  (`auto_install`, `overview`, `sensors_web`, `app.js`); the unused `menu` parameter of some helpers;
  job numbers as literals in Python and JS; the manual path's lock scope (cosmetic). Each is a
  structural change better made with its own tests.

### Not changed

- An installation held for any reason is tried again each pass and recovers by itself; Revoke is
  available while it waits.
- **UI error text:** the first round accepted that the new log lines of step 8 go to stderr and can
  precede an error message in the UI. The product owner did not accept this; it is planned for 0.9.1
  (the lines go to the journal, stderr as in 0.7.17).
- Remaining test gaps: QUALITY_FINAL.md, "Known gaps".
- Existing findings outside 0.9.0: SECURITY_REVIEW.md S1, S2, S4, S12, S13.
