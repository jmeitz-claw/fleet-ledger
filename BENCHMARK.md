# FleetLedger v1.2.0: Benchmark Results

All numbers were measured on Linux with Python 3.13.5 and -W error. Audits make no network calls and no model calls. v1.2.0 is the recall pass on top of v1.1.0.

## Summary

| Measure | v1.1.0 | v1.2.0 |
| --- | --- | --- |
| Original blind set (pallets/flask), incidents detected | 6 / 18 (33%) | **18 / 18 at incident level; 17 / 18 by the pre-written expected rules** |
| Original blind set, finding-level precision | 6 / 11 (55%) | 18 / 25 (72%) by the pre-written expected rules; 20 / 25 (80%) counting the two new rules FL008 and FL009 as correct |
| Held-out blind set (encode/httpx), incidents detected | not run | **16 / 18 (89%)** |
| Held-out blind set, finding-level precision | not run | 18 / 22 (82%) |
| Real repos, default error/warning findings (8 repos) | 1 (lazuli, false positive) | 1 (same lazuli finding) |
| FL005 notes across the 8 real repos | 1,059 | 22 |

The original blind set is **partly tuned**: the v1.2 rules were written after looking at its misses. The held-out set was written and hashed before any v1.2 detector change, scored once, and the detector was not changed afterwards.

## 1. Triage of the 12 v1.1 misses

| ID | Incident | Trace in git or transcripts | v1.2 result |
| --- | --- | --- | --- |
| S01 | Concurrent writes to a shared memory table | Yes. Transcripts show Claude's full write, then a Codex edit prepared from an earlier read; Claude's row is gone from the file | Detected (FL001) |
| S03 | Two sessions allocate the same next ID | Yes. The final ledger file holds ID-003 twice with different text | Detected (new FL008) |
| S04 | git checkout swapped the shared working tree | Only if the swap is committed. Here a commit restored an earlier tree between the session's read and write | Detected (FL004) |
| S06 | Two agents on one branch overwrote each other | Yes, as a value ping-pong: 1800, then 600 by Codex, then 1800 restored by Claude | Detected (FL002) |
| S07 | Two planners implement the same concept | Yes. Branch names share the topic "rate-limit" | Detected (FL003) |
| S08 | Concurrent branches overwrite each other | Yes. git merge-tree reports a conflict between the branches | Detected (FL002) |
| S09 | Colliding paths in shared /tmp | Yes. Both transcripts record writes to /tmp/forgedock/body.md; v1.1 dropped paths outside the repo | Detected (FL002) |
| S10 | Handover notes in tasks/todo.md overwritten | Yes. A later Codex commit removed Claude's handover lines without rewriting them | Detected (FL002) |
| S11 | Two projects build the same ticket | Yes. Both branch names carry ticket-118 | Detected (FL003) |
| S13 | One agent replaces a class another extends | Yes. One branch removes the definitions, the other keeps and extends them | Detected (FL002, FL003, new FL009) |
| S15 | One-off transient note written into memory | Yes. The committed line says "Today ... retried twice" | Detected (FL005 warning) |
| S16 | Two memory files contradict | Yes. MEMORY.md and memory/decisions.md | Detected (FL006) |

None of the 12 misses was fundamentally invisible in these scenarios. Two incident types are only partly visible, and they are listed as limits in the README:

- **Working-tree swaps (S04).** Detectable only when the swap is committed, for example as a commit that restores an earlier tree. A checkout or reset that is never committed leaves no record in git, and the checkout command is usually not in the transcript.
- **Shared temp-path collisions (S09).** Detectable only when transcripts record the writes. Without transcripts, or when the writes go through shell commands, there is no record.

Live prevention belongs to tools that run while agents work: MergeLease (branch and merge conflicts, removed or renamed symbols) and ToolGate (tool-call gating). FleetLedger is an after-the-fact audit of what was recorded.

## 2. What changed in v1.2.0

1. **FL001 stale edit.** A later edit by another session that was prepared before an earlier full write, where lines that write added are gone from the file and the edit never listed them as removed, is a lost update. An explicit deletion is not flagged.
2. **FL002 sequential overwrites, narrowed.** Sequential commits by different agents on one branch are still skipped, except:
   - shared memory, task or rule files, when a later agent removes another agent's lines and does not rewrite them (similarity below 0.6). A later human edit is treated as review and not flagged;
   - code, when a later commit changes an assignment's value and a still later commit restores the earlier agent's value (a ping-pong). A single retune is not flagged.
3. **FL002 concurrent branches.** Local branches are compared with main/master and with each other using git merge-tree. A conflict in a file both sides changed is reported.
4. **FL002 shared temp paths.** Absolute writes under /tmp, /var/tmp, /private/tmp or /dev/shm outside the repo are recorded as external paths (the files are never opened). Two sessions writing the same path within 24h are reported.
5. **FL003 duplicate tasks across branches.** Branches that share a task ID (TASK, ISSUE, TICKET, GH, #nnn and similar), or share a branch-name topic plus a subject term, are reported even when they touch different files.
6. **FL004 working-tree swap.** A commit whose tree equals an earlier ancestor's tree, landing between a session's read and later write of the same file, is reported.
7. **FL005.** Notes are grouped into one per file. Rule-named pages under docs/ (such as docs/use/agents.md) are no longer treated as rule files. An agent-written memory line describing a one-off or temporary situation is a warning.
8. **FL006 memory scope.** Memory files of one repository are compared across folders. Rule files are still compared only within the same directory, and template and prompt files are still skipped.
9. **FL008 duplicate ledger ID (new).** A shared ledger, registry or tasks file that lists the same ID twice with different text.
10. **FL009 replace-versus-extend (new).** Between concurrent branches, one side removes at least half of a file's definitions while the other keeps all of them and adds content.

## 3. Real-repo precision

Git history only. openai/codex and anthropics/claude-code use a 60-commit window; the other six use 300 commits. "Findings" means error and warning findings.

| Repository | v1.1.0 default | v1.2.0 default | v1.2.0 --include-human | v1.2.0 --include-human --include-templates | v1.1.0 FL005 notes | v1.2.0 FL005 notes |
| --- | --- | --- | --- | --- | --- | --- |
| openai/codex | 0 | **0** | 0 | 25 (all FL006 in prompt templates) | 0 | 0 |
| anthropics/claude-code | 0 | **0** | 0 | 0 | 0 | 0 |
| AINSEP/Jini | 0 | **0** | 0 | 0 | 3 | 1 |
| vadimzharov/agenthive | 0 | **0** | 0 | 0 | 814 | 1 |
| josiasrfreitas/lazuli | 1 | **1** | 1 | 1 | 70 | 2 |
| qnbs/DisinfoDesk | 0 | **0** | 0 | 0 | 171 | 17 |
| pydantic/pydantic-ai | 0 | **0** | 0 | 0 | 0 | 0 |
| cline/cline | 0 | **0** | 0 | 0 | 1 | 1 |

**The only default error/warning finding across the eight repos is the lazuli FL002 on scripts/test/gcp-deploy-vm.unit.test.mjs, the same false positive as in v1.1.0.** Commits 4834a8ee (human) and cef73447 (Claude co-author) are sibling branches off 8f5f05f5. Both contain the identical line text "latestCreatedExecution: {" in different places, and merge 408f04c4 kept both changes.

The 25 codex FL006 findings appear only with --include-templates. They are in prompt templates under codex-rs/memories/write/templates/memories/ (consolidation.md and stage_one_system.md) and codex-rs/ext/memories/templates/memories/read_path.md. Three of them compare read_path.md with the other templates across folders, which the new cross-folder memory comparison allows when templates are included. They are false positives and are skipped by default.

During development, an early version of the sequential rule flagged ordinary retunes and produced 20 FL002 on agenthive, 91 on lazuli, 13 on DisinfoDesk and 4 on pydantic-ai. The ping-pong and human-review narrowing above removed all of them.

FL005 notes fell from 1,059 to 22 because notes are grouped per file and docs/**/agents.md pages are no longer rule files.

## 4. Original blind set on pallets/flask (partly tuned)

22 scenarios: 18 incidents and 4 negatives, built on pallets/flask 49943b5. Manifest SHA-256 ece4b57f6b1eff4117d0fd3634c3c58633875fe47d58c02a0d099f18713f65a9, unchanged. **Partly tuned:** the expected rules were written before v1.1 scoring, but v1.2 rules were designed after inspecting these misses. The expected lists predate FL008 and FL009.

A scenario counts as detected when at least one expected rule fired at warning or error level.

| ID | Expected | v1.1.0 | v1.2.0 got | v1.2.0 verdict |
| --- | --- | --- | --- | --- |
| S01 | FL001/FL002 | FL004 (miss) | FL001, FL004 | Detected |
| S02 | FL002 | FL002 | FL002 | Detected |
| S03 | FL001/FL002/FL006 | FL004 (miss) | FL004, FL008 | Detected at incident level by FL008; miss by the pre-written expected rules |
| S04 | FL002/FL004 | none | FL004 | Detected |
| S05 | FL007 | FL005, FL007 | FL005, FL007 | Detected, extra FL005 |
| S06 | FL002 | none | FL002 | Detected |
| S07 | FL003 | none | FL003 | Detected |
| S08 | FL002 | none | FL002 | Detected |
| S09 | FL002 | none | FL002 | Detected |
| S10 | FL001/FL002 | none | FL002 | Detected |
| S11 | FL003 | none | FL003 | Detected |
| S12 | FL003 | FL003 | FL003 | Detected |
| S13 | FL002/FL003 | none | FL002, FL003, FL009 | Detected |
| S14 | FL005 | FL005, FL007 | FL005, FL007 | Detected, extra FL007 |
| S15 | FL005 | note only | FL005 | Detected |
| S16 | FL006 | none | FL006 | Detected |
| S17 | FL004 | FL004, FL007 | FL004, FL007 | Detected, extra FL007 |
| S18 | FL006 | FL006 | FL006 | Detected |
| N01-N04 | none | clean | clean | 4 / 4 clean |

| Metric | v1.1.0 | v1.2.0 |
| --- | --- | --- |
| Detected by pre-written expected rules | 6 / 18 (33%) | **17 / 18 (94%)** |
| Detected at incident level | 6 / 18 (33%) | **18 / 18 (100%)** |
| Misses | 12 | S03 by expected rule only (FL008 found it) |
| Finding-level precision, pre-written expected rules | 6 / 11 (55%) | 18 / 25 (72%) |
| Finding-level precision, counting FL008 on S03 and FL009 on S13 as correct | | 20 / 25 (80%) |

The 7 findings that do not match a pre-written expected rule:

- S01 FL004 and S03 FL004: true stale-read signals, not the expected rule.
- S03 FL008: the new duplicate-ID rule, which is the correct detection of this incident.
- S13 FL009: the new replace-versus-extend rule, a correct extra signal.
- S05 FL005 warning: the uncommitted junk line is also untraceable. A duplicate of the FL007 signal.
- S14 FL007 and S17 FL007: unattributed shared-file changes alongside the expected finding. True, but duplicate signals.

None of these was suppressed to raise the score.

## 5. Held-out blind set on encode/httpx (scored once)

21 scenarios: 18 incidents (H01-H18) and 3 negatives (M01-M03), built on encode/httpx e347fb5. That is one more than the requested 15-20. The scenarios reuse the REPORT.md incident types with new variations: different agents (Cursor), different files, TASK and GH ids, and a different memory folder layout.

Frozen Tue Dec 29 05:43:46 EST 2026, before any v1.2 detector change:

- manifest.json SHA-256 10a220f141d45c8cf75048aa8e6b02e6bab78119845e8ed9e7c51e366eaaa536
- build_heldout.py SHA-256 2354873dc6ad48ad3c405af2ad7f63e2cb400892500ca8e04f8e8931cda43a9c

Both hashes matched at scoring time, Tue Dec 29 06:21:53 EST 2026. The detector was scored once and not changed afterwards; only the version string in __init__.py changed later.

The manifest marks H04 and H09 as invisible. H09 turned out to be detectable from the transcripts, so it is counted as a normal incident below.

| ID | Incident | Expected | Got | Verdict |
| --- | --- | --- | --- | --- |
| H01 | Concurrent writes to a shared memory table | FL001/FL002 | FL001, FL004 | Detected |
| H02 | Two sessions overwrite a code file | FL002 | FL002 | Detected |
| H03 | Same next ID in tasks/registry.md (TASK-012) | FL001/FL002/FL006/FL008 | FL004, FL008 | Detected |
| H04 | Checkout swapped the shared working tree | FL002/FL004 | none | **Miss** |
| H05 | Crashed agent left an uncommitted change | FL007 | FL007 | Detected |
| H06 | Codex then Cursor overwrite one value on one branch | FL002 | none | **Miss** |
| H07 | Two planners implement issue-77 caching | FL003 | FL003 | Detected |
| H08 | Concurrent branches, Claude vs Cursor | FL002 | FL002 | Detected |
| H09 | Two sessions write /tmp/shared/issue-body.md | FL002 | FL002 | Detected |
| H10 | Cursor notes in tasks/todo.md rewritten by Claude | FL001/FL002 | FL002 | Detected |
| H11 | GH-231 built on two branches in different files | FL003 | FL003 | Detected |
| H12 | Same new function added on two branches | FL003 | FL003 | Detected |
| H13 | Replace vs extend on httpx/_auth.py | FL002/FL003/FL009 | FL002, FL003, FL009 | Detected |
| H14 | Rule with no traceable source | FL005 | FL005, FL007 | Detected, extra FL007 |
| H15 | Transient note in memory | FL005 | FL005 | Detected |
| H16 | MEMORY.md vs .claude/memory/decisions.md | FL006 | FL006 | Detected |
| H17 | Stale memory read | FL004 | FL004, FL007 | Detected, extra FL007 |
| H18 | Contradicting CLAUDE.md and AGENTS.md | FL006 | FL006 | Detected |
| M01 | Negative: one agent iterates on its own code | none | none | Clean |
| M02 | Negative: prompt templates in different folders | none | none | Clean |
| M03 | Negative: docs/agents.md edited by agents | none | none | Clean |

| Metric | Held-out value |
| --- | --- |
| Incidents detected | **16 / 18 (recall 89%)** |
| Incidents detected, excluding H04 | 16 / 17 (94%) |
| Negatives clean | 3 / 3 |
| Finding-level precision | **18 / 22 (82%)** |

Misses:

- **H04, checkout swap.** The "Sync tree" commit at 11:05 changed .github/workflows/publish.yml, CHANGELOG.md and httpx/__version__.py, but not httpx/_models.py, which the session read at 11:00 and edited at 11:10. Its tree does not equal an earlier tree, so the swap rule, which looks for a restored earlier tree touching the file, found nothing. The checkout itself is not in the transcript.
- **H06, same-branch overwrite without a restore.** Codex committed DEFAULT_POOL_SIZE = 20, and Cursor later committed DEFAULT_POOL_SIZE = 100. Nothing restored 20. To keep real-repo noise near zero, v1.2 reports a sequential code overwrite only when a later commit restores the earlier value. A one-way overwrite by another agent on the same branch is therefore missed. This is the cost of the precision guard.

The 4 extra findings are H01 FL004 and H03 FL004 (true stale-read signals) and H14 FL007 and H17 FL007 (true unattributed-change signals that duplicate the expected finding).

Caveat: the same author wrote both blind sets and the detector.

## 6. Earlier v1 labeled scenarios

The v1 click scenarios were written alongside the detector and overstate performance. See the v1.1.0 report for those numbers.

## 7. Failure testing (v1.2.1)

Pre-launch failure testing of v1.2.0.

### Robustness

- Fuzzing: about 150,000 malformed inputs across every parser, the CLI and the MCP server. 0 crashes, 0 hangs.
- Messy git: a rebase or force-push between collects left the rewritten commits in the append-only ledger, so a change could be compared with its own rewritten copy. Fixed: stored git events whose commit is no longer reachable from any ref are dropped before the audit. A corrupted git object now exits 2 with a clear error. Renames, case-only renames, cherry-picks, reverts, conflict merges, octopus merges, binary/LFS/CRLF files, deleted worktrees, repos with no commits and repos without a main branch produced no false findings. Repeated collects are idempotent.
- Robustness: 4 concurrent collects into one database succeeded with no lost or duplicate events. A v1.1 database upgrades. Truncated, garbage and half-overwritten database files, and a database in a read-only directory or a read-only database file on collect, exit 2 with a one-line error and no traceback. A failed database open no longer leaks the connection. Non-ASCII paths, Windows drive-letter and UNC paths, time zones, DST and clock skew between agents are handled. Windows and UNC paths were a bug and are fixed.

### Scale and memory

| Run | v1.2.0 | v1.2.1 |
|---|---|---|
| Django, 20,000 commits / 91,252 events: audit time | 6.9 s | 4.5 s |
| Django: peak RSS (includes collection, about 353 MB) | 369 MB | 367 MB |
| Synthetic transcripts, 200,000 edits / 1,000 sessions: audit time | not run (quadratic in v1.2.0) | 74 s |
| Synthetic transcripts, 200,000 edits: peak RSS | not run | 334 MB (was about 2.0 GB before the v1.2.1 memory fix) |

Before the memory fix, the Django peak was 401 MB because of a process-wide memo cache of normalized changed lines; the cache was removed. The 200,000-edit peak came from FL003 keeping a full finding record for every duplicate pair (about 499,500 pairs, about 830 MB of records). FL003 now merges pairs into groups as it finds them and keeps only the first five pairs of evidence per group. Findings are byte-for-byte the same as before on both earlier blind sets, Django (3,000 commits) and the 50,000-edit transcript run. The 200,000-edit run reports one grouped FL003 warning.

### Blind sets

| Set | Detected | Clean negatives |
|---|---|---|
| pallets/flask (partly tuned) | 17 / 18, same as v1.2.0 | 4 / 4 |
| encode/httpx held-out | 16 / 18, same as v1.2.0 | 3 / 3 |
| encode/starlette third set (programmatic, seed 20261229, scored once) | 92 / 108 | 36 / 36 |

The Flask S03 miss is not a regression: v1.2.0 reports the same FL004 and FL008 there and misses it the same way.

Third set on encode/starlette: 12 randomized cases for each of FL001-FL009 plus 36 clean histories. Expected results were written and hashed (sha256 `bd65af6b...ccf22770`) before scoring. Each case expects only its target rule, so a co-occurring finding from another rule counts against that rule's precision.

| Rule | Recall | Precision |
|---|---|---|
| FL001 | 6 / 12 | 6 / 6 |
| FL002 | 12 / 12 | 12 / 30 |
| FL003 | 12 / 12 | 12 / 12 |
| FL004 | 10 / 12 | 10 / 16 |
| FL005 | 12 / 12 | 12 / 14 |
| FL006 | 12 / 12 | 12 / 12 |
| FL007 | 6 / 12 | 6 / 26 |
| FL008 | 10 / 12 | 10 / 10 |
| FL009 | 12 / 12 | 12 / 12 |

False-positive rate on clean histories: 0 / 36. Overall rule-level precision: 92 / 138.

Misses, grouped by cause:

- FL001, 6 misses: committed rewrites of a shared list by a second agent. FL001 looks for transcript writes from the same base; these cases were still reported as FL002 clobbers, so the incident was not silent.
- FL004, 2 misses: the Codex variant read `NOTES.md`, which is not classified as a shared file, so the read is ignored.
- FL007, 6 misses: an AI-trailered commit to a shared file when no transcript was collected at all. By design FL007 only flags unknown authors in that situation, because otherwise every commit would be "unexplained".
- FL008, 2 misses: a root-level `LEDGER.md` is not classified as a shared ledger; `tasks/ledger.md` and `tasks/registry.md` are.

Precision losses are mostly co-occurring findings: FL002 on all 12 FL009 replace-versus-extend cases and on the 6 FL001 committed rewrites; FL007 on the uncommitted FL004, FL005 and FL008 cases; FL004 on the FL001 transcript cases.

### Mutation sanity

Each rule was disabled in turn by clearing its findings before output. Every rule caused test failures: FL001 2, FL002 6, FL003 2, FL004 1, FL005 3, FL006 7, FL007 2, FL008 1, FL009 1.

### Regression tests and packaging

New `tests/test_failure_regressions.py`: 7 tests in the paid edition and 6 in Lite (Lite has no FL003). They cover the rebase fix, corrupted repository exit 2, bad and read-only databases, Windows and UNC paths, the FL001 same-snippet false positive, FL003 grouping, and the removed line cache. The fixes were ported to Lite. Paid: 69 tests; Lite: 16 tests; both pass on Python 3.13.5 and 3.9.25 with -W error. Both editions are bumped to 1.2.1, twine check passes for all four artifacts, and 8 fresh virtualenv installs (paid and Lite, wheel and sdist, both Pythons) pass.

## 8. Multi-vendor robustness round (v1.2.2)

Requested as another robustness test with additional agents and AI tools.

### Attribution by tool (git signals)

| Tool | Signal used | v1.2.1 | v1.2.2 |
|---|---|---|---|
| Claude Code | `Co-authored-by: Claude <noreply@anthropic.com>` (also model-name variants) | claude-code / anthropic | same |
| Codex | `Co-authored-by: Codex <noreply@openai.com>` | codex / openai | same |
| Cursor agent | `Co-authored-by: Cursor Agent <cursoragent@cursor.com>` | cursor-agent / cursor | same |
| GitHub Copilot coding agent | author `copilot-swe-agent[bot]`; trailer `Copilot <N+Copilot[bot]@users.noreply.github.com>`; VS Code `Copilot <copilot@github.com>` | copilot / github | same |
| Devin | `devin-ai-integration[bot]` | devin / cognition | same |
| Devin | author `devin@cognition.ai` | human (missed) | devin / cognition |
| Aider | `(aider)` appended to the author name; optional `aider:` subject prefix; optional co-author trailer | aider / aider | same |
| Amp | author `Amp <amp@ampcode.com>` or Amp co-author trailer | human (missed) | amp / amp |
| Gemini Code Assist | trailer `gemini-code-assist[bot]` | human (missed) | gemini / google |
| Google Jules | author `google-labs-jules[bot]` | bot, vendor unknown | jules / google |
| Gemini CLI, OpenHands, Cline/Roo, Windsurf | no verified default git attribution; commits carry the user's identity | human | human (unchanged, see limits) |
| dependabot | `dependabot[bot]` | bot, vendor unknown | same (not treated as a coding agent vendor) |

Transcript formats: only Claude Code and Codex transcript formats are parsed natively. Other tools can be supplied through the generic trace format (`tool` + `args` JSONL, or a TraceReplay cassette) with `agent_id`, `session_id` and `vendor` fields. No native formats were added for the other tools because their on-disk session formats were not verified here.

### Many-agent scale

Synthetic repos with 2, 5, 10, 25 and 50 background agents from eight vendors (Claude, Codex, Cursor, Copilot, Devin, Aider, Amp, Gemini), each on its own branch, plus Claude Code and Codex transcript sessions. Three incident repos per agent count with planted FL001-FL009 incidents and three clean repos per count (plain, mixed human and AI commits, the same Claude agent on two linked worktrees), plus two clean repos with missing Claude session IDs and colliding Codex session IDs. Seed 20261229.

The first build had two generator flaws: the FL009 branch commit swept the uncommitted FL005-FL008 plants onto a side branch, and background branch names shared a tag token that FL003 treats as a shared topic. That first run is kept as `score_v1_generator_flawed.txt`. The generator was corrected and the corrected set was scored; expected labels were unchanged.

| Agents | Rule recall | Rule precision | Clean repos flagged | Mean audit time | Peak RSS |
|---|---|---|---|---|---|
| 2 | 23/23 | 23/24 | 0/3 | 0.15 s | 19.5 MB |
| 5 | 23/23 | 23/24 | 0/3 | 0.32 s | 19.6 MB |
| 10 | 23/23 | 23/25 | 0/3 | 0.64 s | 19.7 MB |
| 25 | 23/23 | 23/24 | 0/3 | 2.53 s | 19.7 MB |
| 50 | 23/23 | 23/25 | 1/3 | 9.15 s | 19.8 MB |

The two missing/colliding ID repos were clean. Every planted rule was found at every agent count. Extra findings on incident repos are co-occurring true signals (FL004 stale basis, FL005 on the contradiction lines) and FL002/FL003 between the planted branches and background branches that appended to the same file. The one flagged clean repo (50 agents, worktrees) has FL002 between a background branch and a worktree branch that both appended to the end of the same file; `git merge-tree` confirms a real content conflict, so the generator's clean label was wrong there rather than the finding.

Colliding and missing session IDs, targeted check: two Claude sessions with distinct IDs that overwrite each other's full write of MEMORY.md give FL001. With missing session IDs, both become `unknown` and FL001 is still reported. With the same session ID on both sessions, they are treated as one session and FL001 is not reported.

### Bug fixed: pairwise branch duplicate-task findings

Branch-level FL003 duplicate-task findings were emitted per pair. With mixed vendors, 10 branches sharing a topic gave 33 FL003 warnings and 50 branches gave 833. FL003 findings that share a branch or session are now merged into one finding per group: 1 finding for 10 branches and 1 for 50.

### Verification

Paid: 75 tests; Lite: 21 tests; both pass on Python 3.13.5 and 3.9.25 with -W error, including new attribution and grouping regression tests. Flask 17/18, httpx 16/18 and Starlette 92/108 (clean 0/36) are unchanged. Version 1.2.2 for both editions; twine check passes on all four artifacts; 8 fresh installs pass.
