# FleetLedger v1.2.0: Engineering Review, Hardening and Limits

v1.2.0 is a local recall pass on top of v1.1.0.

## 1. Tests and cross-version verification

| Suite | Tests | Python 3.13.5 -W error | Python 3.9.25 -W error |
| --- | --- | --- | --- |
| tests/test_fleet_ledger.py, test_hardening.py, test_precision.py | 46 | pass | pass |
| tests/test_recall.py (new this round) | 16 | pass | pass |
| **Paid total** | **62** | **OK** | **OK** |
| Lite: free-editions/fleet-ledger/tests | 10 | OK | OK |

The new tests cover:

- FL001: a later edit from a stale base that drops an earlier full write, and an explicit deletion that must not be flagged.
- Sequential FL002: an assignment ping-pong between agents is flagged; a single retune is not; an agent dropping handover notes is flagged; a later human edit of agent notes is not.
- Branches: concurrent-branch conflict, replace-versus-extend (FL009), and the same ticket on two branches (FL003).
- FL008 duplicate ledger IDs, and unique IDs staying clean.
- FL006 cross-folder memory contradiction.
- FL005 transient memory warning, notes grouped per file, and docs/**/agents.md not treated as a rule file.
- External temp paths: the path helper, and two sessions writing the same /tmp path.

Two v1.1 tests asserted that a sequential Codex commit changing a timeout Claude had set is not a clobber. That case is the S06 pattern. They still pass because v1.2 flags a sequential code overwrite only when a later commit restores the earlier value, and those tests have no restore. The SARIF rule-count assertion was updated from 7 to 9.

## 2. Packaging

- Version bumped to 1.2.0 for both editions.
- Paid: dist/fleet_ledger-1.2.0-py3-none-any.whl and dist/fleet_ledger-1.2.0.tar.gz. twine check --strict passed on both.
- Lite: fleet_ledger-1.2.0-py3-none-any.whl and .tar.gz. twine check --strict passed on both.
- Fresh virtual environments: paid and Lite, wheel and sdist, on Python 3.13.5 and Python 3.9.25, 8 installs. In every install the CLI reported 1.2.0, the demo ran, and the installed test suite passed with -W error. The Lite demo reports only FL001, FL005 and FL007. fleet_ledger_lite.mcp_server is not importable.
- The Lite artifact check lists known version suffixes. 1.2.0 was added to that list; without it the sdist root directory was misread as a package.

## 3. Free Lite edition

Lite was rebuilt from the v1.2 paid source. It keeps the FL001, FL002, FL005 and FL007 improvements, including sequential overwrite detection, concurrent-branch conflicts and shared temp-path collisions. The FL003, FL004 and FL006 detectors and helpers, the duplicate-task, duplicate-ledger and worktree-swap detectors, SARIF, PR comments and the MCP server are removed from the Lite source. FL008 and FL009 metadata is removed from Lite. Branch comparison still computes the FL009 result internally but discards it, so Lite never reports it.

## 4. Recall changes in v1.2.0

| Miss | Change |
| --- | --- |
| S01 lost update by a later stale edit | FL001 treats a later edit from a stale base as a lost update when the earlier full write's lines vanished without being listed as removed |
| S03 same next ID twice | New FL008 scans shared ledger, registry and tasks files for a repeated ID with different text |
| S04 committed tree swap | FL004 reports a commit that restores an earlier tree between a session's read and later write |
| S06 same-branch overwrite between agents | Sequential commits count only for an assignment ping-pong: the value changes and a later commit restores it |
| S07, S11 duplicate tasks across branches | FL003 matches shared task IDs or branch-name topics even across different files |
| S08 concurrent-branch clobber | FL002 uses git merge-tree between local branches and main |
| S09 shared /tmp collision | Transcript adapters keep absolute temp paths outside the repo as external paths; FL002 reports two sessions writing the same one |
| S10 handover overwrite | Sequential FL002 on shared files when a later agent removes another agent's lines without rewriting them |
| S13 replace versus extend | New FL009, plus the concurrent-branch FL002 |
| S15 transient memory note | FL005 warning for agent-written memory lines about one-off situations |
| S16 cross-folder memory contradiction | FL006 compares memory files across folders within one repository |

Bug found while integrating: FL009 shared its deduplication key with the concurrent-branch FL002, so FL009 was suppressed whenever the branches also conflicted. The keys are now separate.

## 5. Precision guards kept

- Real repos, default settings: 0 error/warning findings except the known lazuli false positive, unchanged from v1.1.0.
- The first sequential rule flagged ordinary retunes (20 agenthive, 91 lazuli, 13 DisinfoDesk, 4 pydantic-ai). Narrowing it to ping-pong restores, and ignoring later human edits of shared files, brought those back to zero.
- FL005 notes across the eight repos: 1,059 in v1.1.0, 22 in v1.2.0.
- With --include-templates, codex FL006 rises from 22 to 25 because cross-folder memory comparison now links a third prompt template. Default settings skip templates, so the default stays 0.

## 6. Scores

| Set | Recall | Finding precision |
| --- | --- | --- |
| Original flask blind set (partly tuned) | 17 / 18 by pre-written expected rules; 18 / 18 at incident level | 72% by pre-written expected rules; 80% counting FL008 and FL009 as correct |
| Held-out httpx set (scored once) | 16 / 18 (89%) | 82% |

Held-out misses: H04 (checkout swap whose commit did not restore an earlier tree or touch the file the session edited) and H06 (one-way same-branch overwrite with no restore).

## 7. Known limits (v1.2.0)

1. **Held-out recall is 89%, not 100%.** H06 shows the precision trade-off: one-way sequential overwrites of code on one branch are not reported.
2. **Uncommitted working-tree swaps are invisible** unless a commit records the restored tree. Live guards such as MergeLease, and one worktree per session, are the prevention.
3. **Shared temp-path collisions need transcripts** that record the writes. ToolGate is the live guard for tool calls.
4. **Branch rules only see local branches.** Public clones usually have only the default branch locally, so branch rules rarely fire on them, which also keeps their noise low.
5. **Extra findings remain.** Stale-basis FL004 and unattributed-change FL007 often fire alongside the main finding for the same incident. They are true signals but duplicate it, and they lower finding-level precision.
6. **The lazuli FL002 false positive remains**: identical line text in different places on sibling branches.
7. **Attribution ceiling.** Shell edits without a file-edit tool call or trailer stay unknown.
8. **Compressed Codex rollouts** (.jsonl.zst) are not read.
9. **FL006 is heuristic** and only flags contradictions for review.
10. **Both blind sets were written by the same author as the detector.**

## 8. Failure testing (v1.2.1)

v1.2.1 is the pre-launch failure-testing pass on v1.2.0.

Bugs found and fixed during failure testing:

1. After a rebase, amend or force-push, rewritten commits stayed in the append-only ledger and could be compared with their own copies. Unreachable stored git commits are now dropped before the audit.
2. A corrupted repository crashed or gave no clear status. It now exits 2 with an error message.
3. Windows drive-letter and UNC paths from transcripts were mishandled. Fixed.
4. A failed database open leaked the connection. Fixed. Corrupt, garbage and read-only databases now exit 2 with a one-line error.
5. FL001 flagged two sessions that replaced the same snippet with unrelated text as a lost update, which produced about 310,000 bogus findings on the synthetic transcript test. Fixed.
6. FL003 emitted one warning per duplicate pair (499,500 on the 200,000-edit test). Overlapping pairs are now merged into one finding per group.
7. Memory: the normalized-line memo cache raised the Django peak from about 369 MB to 401 MB and was removed (367 MB now). FL003 stored every duplicate pair as a full finding record, which pushed the 200,000-edit transcript peak to about 2.0 GB; pairs are now grouped as they are found (334 MB now, audit 74 s).

Verification: 69 paid and 16 Lite tests pass on Python 3.13.5 and 3.9.25 with -W error, including new regression tests for these fixes in both editions. twine check passes, and 8 fresh installs pass. Disabling any one rule makes at least one test fail. Flask 17/18 and httpx 16/18 are unchanged from v1.2.0.

Third blind set (encode/starlette, 108 positives and 36 clean histories, scored once): 92/108 detected, 0/36 clean histories flagged. Per-rule recall: FL001 6/12, FL002 12/12, FL003 12/12, FL004 10/12, FL005 12/12, FL006 12/12, FL007 6/12, FL008 10/12, FL009 12/12.

Known failures added in v1.2.1 (not tuned after the blind score):

1. FL001 does not flag committed rewrites of a shared file by another agent; FL002 reports them as clobbers.
2. `NOTES.md` and root-level `LEDGER.md` are not treated as shared files, so FL004 misses stale reads of `NOTES.md` and FL008 misses duplicate IDs in a root `LEDGER.md`.
3. FL007 does not flag an AI-trailered shared-file commit when no transcripts were collected at all.
4. FL002 also fires on replace-versus-extend branch conflicts, which lowers its precision when each case is labeled with one rule.
5. The earlier limits remain: H04 checkout swap, H06 one-way same-branch overwrite, and the lazuli FL002 false positive.
6. The Lite and paid distributions share the name `fleet_ledger` on disk; that naming decision is still open.

## 9. Multi-vendor robustness round (v1.2.2)

Changes:

1. Git attribution now recognizes Devin authored as `devin@cognition.ai` / `devin@cognition-labs.com`, Amp (`Amp <amp@ampcode.com>` as author or co-author), the Gemini Code Assist co-author trailer, and the Google Jules bot. These were previously attributed to a human or to an unknown bot. `amp:`, `gemini:` and `jules:` count as AI agents in the rules.
2. FL003 branch-level duplicate-task findings are grouped: 50 branches sharing a topic went from 833 warnings to 1.

Limits found:

1. Gemini CLI, OpenHands, Cline/Roo and Windsurf commits carry the user's git identity and have no verified default attribution marker, so they are attributed to a human. Their activity is only attributable through transcripts in the generic trace format with explicit agent and vendor fields.
2. Aider marks only the committer, not the author, when it commits changes it did not author; such commits follow the author and stay human.
3. Two different sessions that share one session ID are treated as the same session, so a lost update between them is not reported.
4. Only Claude Code and Codex transcripts are parsed natively.
5. Earlier known limits from v1.2.1 remain.
