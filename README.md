# FleetLedger

**FleetLedger builds one local timeline of who changed what across git history and AI coding agent transcripts, then audits shared files for lost updates, clobbers, rule drift, and unattributed changes.**

When several AI coding agents work in the same repository, they share code, memory notes (`MEMORY.md`), rule files (`CLAUDE.md`, `AGENTS.md`), and task lists (`TASKS.md`). They overwrite each other's updates and leave behind rules nobody can trace. FleetLedger reads the records agents already leave behind (git history including branches and worktrees, Claude Code JSONL transcripts, OpenAI Codex CLI rollout JSONL transcripts, and TraceReplay cassettes) and builds one append-only SQLite timeline. No agent cooperation, no LLM calls, no network. It is read-only on your repository.

This repository contains the source of the free **FleetLedger Lite** edition (MIT). The paid FleetLedger Pro edition is sold on Gumroad.

Python 3.9 or newer. Uses only the Python standard library.

## Free version

FleetLedger Lite is the free, MIT-licensed edition. Its full source and tests are in this repository.

Install from source:

```bash
git clone https://github.com/jmeitz-claw/fleet-ledger.git
cd fleet-ledger
pip install .
fleet-ledger demo
```

The v1.2.2 wheel and source distribution are also attached to the [v1.2.2 release](https://github.com/jmeitz-claw/fleet-ledger/releases/tag/v1.2.2):

```bash
pip install fleet_ledger-1.2.2-py3-none-any.whl
```

PyPI: `pip install fleet-ledger` (the free package is being published to PyPI; until it appears there, install from source or from the release files).

Lite includes:

- **FL001** lost update on a shared memory or task file
- **FL002** clobber: one agent removes lines another agent (or an unknown author) added shortly before, including sequential overwrites that look like clobbers, concurrent-branch conflicts, and shared `/tmp` path collisions
- **FL005** rule or memory drift, including rule lines with no traceable source
- **FL007** unattributed change to a shared file
- `blame`, which shows the agent, session and time for each line of a file
- Markdown or JSON output

## Quick start

```bash
# Self-contained demo with a planted lost update, rule drift and unattributed change
fleet-ledger demo

# Collect git history and local agent transcripts into an append-only SQLite ledger
fleet-ledger collect --repo . \
  --transcripts ~/.claude/projects/ \
  --transcripts ~/.codex/sessions/

# Audit the ledger (Markdown or JSON)
fleet-ledger audit --repo . --format markdown
fleet-ledger audit --repo . --format json

# Blame any rule, memory or code file line by line
fleet-ledger blame CLAUDE.md --repo .
```

- `.fleetledgerignore` in the repo root, and `--exclude GLOB` (repeatable), skip matching paths. Patterns follow gitignore style.
- `--include-human`: also report FL002 clobbers where both authors are human.
- Exit codes: `0` clean, `1` findings at or above `--fail-on` (`error`, `warning` [default], `note`, or `none`), `2` invalid arguments, a missing ledger, a corrupted repository, or an unreadable database.

Identity is inferred only from transcript metadata, git author fields, and explicit commit trailers (`Co-authored-by:`, `Agent:`, `Session-Id:`). When identity cannot be established, FleetLedger records `unknown` and never guesses. Git attribution recognizes Claude Code, Codex, Cursor, the GitHub Copilot coding agent, Devin, Aider, Amp, Gemini Code Assist and Google Jules.

## Pro version

FleetLedger Pro adds:

- **FL003** duplicate work across branches or sessions
- **FL004** stale basis: an agent acts on a shared note that changed after it read it
- **FL006** contradiction review for opposing rule or memory lines
- **FL008** duplicate ledger IDs
- **FL009** replace-versus-extend conflicts between concurrent branches
- SARIF 2.1.0 and pull request comment output
- A local stdio MCP server

**FleetLedger Pro on Gumroad, $29 one-time:**

[Get FleetLedger Pro on Gumroad](https://meitzcraft7.gumroad.com/l/aaqvbw)

## Benchmark and failure testing

Measured results for the Pro edition unless noted. See [BENCHMARK.md](BENCHMARK.md) and [REVIEW.md](REVIEW.md) for the full tables and caveats.

| Set | Result |
| --- | --- |
| Original blind set (pallets/flask, partly tuned), 18 incidents | 18 / 18 detected at incident level; 17 / 18 by the pre-written expected rules |
| Held-out blind set (encode/httpx, scored once), 18 incidents | 16 / 18 detected; 3 / 3 negatives clean; finding-level precision 18 / 22 |
| Third blind set (encode/starlette, scored once), 108 incidents | 92 / 108 detected; 0 / 36 clean histories flagged |
| Eight real repositories, default settings | 1 error/warning finding in total (a known false positive in lazuli) |
| Multi-vendor round, 2 to 50 mixed agents | 23 / 23 planted problems found at every agent count; 50-agent audit about 9.2 s, peak RSS under 20 MB |
| Django history, 20,000 commits / 91,252 events | audit 4.5 s |
| Synthetic transcripts, 200,000 edits / 1,000 sessions | audit 74 s, peak RSS 334 MB |

Failure testing (v1.2.1 and v1.2.2) fixed rewritten commits left in the ledger after a rebase or force-push, unclear exits on corrupted repositories and databases, Windows and UNC transcript paths, an FL001 false positive, and memory growth on large inputs. About 150,000 malformed inputs caused 0 crashes and 0 hangs.

The blind-set figures come from incidents deliberately planted into real open-source repositories plus clean controls. They do not measure accuracy on naturally occurring failures. Both blind sets were written by the same author as the detector.

Tests: `python -W error -m unittest discover -s tests -t tests`.

## Known limits

- Uncommitted working-tree swaps leave no record in git, so they are not reported.
- Shared temporary-file collisions are reported only when transcripts record the writes.
- A one-way overwrite of code by another agent on the same branch is not reported unless a later commit restores the earlier value.
- Gemini CLI, OpenHands, Cline/Roo and Windsurf commits carry the user's git identity and have no verified default attribution marker, so they are attributed to a human unless their activity is supplied in the generic trace format.
- Only Claude Code and Codex transcripts are parsed natively; other tools can use the generic trace format or TraceReplay cassettes.

## License

MIT License. See [LICENSE](LICENSE).
