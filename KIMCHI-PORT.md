# dk — delegate-kit CLI ported to Kimchi

Port of the delegate-kit (Claude Code plugin) CLI into `.kimchi/bin`. Pure git+JSON
tooling, no Claude coupling. Sources: delegate-kit `bin/{partition,squash,events,compose,check}.py`
and `hooks/git_guard.py`.

## Subcommands — `sh .kimchi/bin/dk <cmd>`

| command   | ported file              | what it does |
|-----------|--------------------------|--------------|
| `partition` | `dk-core/partition.py` | `map/plan/check/show/worktrees/join/auto/calibrate` work partitioner (git+json only, ported as-is). Kimchi addition: optional WU field `delivers` groups clusters into reviewable **deliverables** (one branch/MR each, stacked ship-oldest-first) emitted as a `deliverables` section in the plan; auto-buckets by directory prefix otherwise (AUTO_DELIVERABLES), with soft DELIVERABLE_CONFLICT / DELIVERABLE_OVERSIZE (>8 primary files) warnings |
| `squash`    | `dk-core/squash.py`    | fold `[Wn]`-tagged commits into one commit per tag via `git rebase -i` |
| `events`    | `dk-core/events.py`    | summarise `state/events.jsonl` (needs a Kimchi size-meter hook to write it) |
| `compose`   | `dk-core/compose.py`   | splice integration fragments into delegate-kit agent templates → a Kimchi agents dir |
| `git-guard` | `dk-core/git_guard.py` | block destructive git commands (stash/rebase/checkout/…, `add -A`, any push) in subagent command strings |
| `bench`     | —                      | deferred: needs a Kimchi transcript adapter (Claude-format JSONL parser not ported) |

## Config

`KIMCHI_DK_DIR` (default `~/.local/share/kimchi/delegate-kit`) is the single base dir for
`calibration.json`, `state/`, templates and the ledger. The launcher sets it when unset;
every ported script honours it.

## Decisions

- **D1 (config surface): the Kimchi default root beats the Claude default.** With nothing set,
  `hooks/meter.py`, `bin/events.py` and `bin/compose.py` all resolve
  `~/.local/share/kimchi/delegate-kit` — writer and readers agree out of the box. Precedence:
  `$KIMCHI_DK_DIR` always wins; an explicit `$CLAUDE_CONFIG_DIR` (the Claude Code override) goes
  to `$CLAUDE_CONFIG_DIR/delegate-kit`; only then the Kimchi default. The earlier arrangement
  (`~/.claude/delegate-kit` as the bare fallback) had the meter's writer and the `dk`
  readers landing in different trees with nothing set.
- **D2 (wiring surface): no Claude hook wiring on this branch.** `hooks/hooks.json` carries no
  `PreToolUse` entry: the ported guard takes a command line, not a Claude payload, and a hook
  that exits 2 on every call while denying nothing is worse than no hook. Wire
  `dk git-guard -- '<command line>'` wherever your harness gates subagent shell calls
  (the Claude Code line keeps the payload-hook form). `bin/check.py` pins both decisions.

## Port notes

- `partition`, `squash`: ported as-is, paths re-based (`~/.claude/delegate-kit` → `$KIMCHI_DK_DIR`).
- `events`: re-based to `$KIMCHI_DK_DIR/state/events.jsonl`; same JSONL format.
- `compose`: writes into `--agents-dir` (default `<cwd>/.kimchi/agents`); keeps Claude template
  tool names as-is (no renaming); refuses to overwrite your existing custom agents unless `--force`;
  MCP detection re-scoped to `~/.config/kimchi/harness/mcp.json`.
- `git-guard`: standalone scanner over argv words, `$(...)`, backticks, `sh -c`/`bash -c` args;
  Claude hook payload and the PowerShell-tool mention dropped (any shell tool is scanned). The CLI
  entry preserves word/quoting boundaries (`shlex.join` when words arrive separately) and fails open.
  `hooks/hooks.json` no longer wires it as a Claude hook — feeding it a hook payload would deny
  nothing; wire `dk git-guard -- '<command line>'` where your harness gates subagent shell calls.
- `meter`: `hooks/meter.py` honours `$KIMCHI_DK_DIR` for state/events/config, so writer and
  `dk events` agree on `state/events.jsonl`. Wiring it to subagent events is harness-side
  (the Kimchi side has no hook system; see the Kimchi playbook addendum).
- `check`: ported — same guardrails (determinism, starved agents, real grants, roster, director
  model stickiness, selftests) against the new compose CLI; the Claude-only instal/hook checks
  (`--home` installs, `dk hook` launcher, executer hook frontmatter) were dropped with the features
  they tested.
- `bench`: not ported — Claude transcript format adapter required.

`--selftest` is implemented by `partition` (full self-test incl. worktree/join against a scratch repo), `squash` (in-memory check of the folding logic, no repo), `events` (log parsing/summarise checks) and `git-guard` (196 rule cases); `compose` has none — its splice path is covered by the functional test suite.