# Partitioning, pipelining and the git guard

Reference for [SKILL.md](SKILL.md). Read it when work fails the skip gate or needs more than one executer.

## Why partition

Size work at planning time, before anyone is spawned. The sizing target is ~100k peak context per agent; at the measured rule of thumb (peak ≈ 20k + ~2.5k per tool call) that is about 30 tool calls. You control it by how you scope. The executer's runtime budget (L1 ~40 calls, L2 60 calls or 120k, L3 150k, `maxTurns: 150`; thresholds in `~/.claude/delegate-kit/config.json`) is only a backstop.

The gate applies to the main agent and the director alike: before spawning more than one executer for an objective, or one executer on work that fails the skip gate, have a schedule.

## Procedure

1. **Skip gate.** At most ~15 files, at most 3 areas, and no "build X, then apply X everywhere" shape: one executer, no schedule, no tag. Decide by judgment; don't spend a tool call on it.

2. **Write the work-unit (WU) list**, saved as `wus.json`:
   `[{id, title, kind, seeds:{symbols,patterns,paths,globs}, depends_on, readonly?, size?}]`
   - `kind` is one of `build|apply|wire|verify|fix|research`. `seeds` say where to start looking. `size` is `small|medium|large`.
   - `fix` applies review findings.
   - `research` is read-only, never collides, runs in parallel with anything, and gets no commit tag. Split a large audit into `research` units, one slice per researcher.

3. **Get a schedule.**
   - Run it yourself: `sh ~/.claude/delegate-kit/bin/dk partition auto --wu wus.json --out-dir DIR`
   - Or spawn the partitioner with the WU list in its brief; prefer this when the map needs judgment. The director has no tools, so it always spawns the partitioner.
   - When clusters overlap only on additive files, add `--isolation worktree` with `--run NAME` and repeatable `--additive GLOB` (WUs may also declare `seeds.additive`). `*.md` is always additive; code files never, unless declared.
   - You get layers, clusters, file counts, a cost estimate per cluster (est USD and cumulative input) and warnings, backed by `schedule.json` with `base_sha`.
   - Don't read source files to check the map. If a cluster looks wrong, ask the partitioner or run `dk partition show <Cn> --plan schedule.json`.

4. **Interfaces first.** Layer 0 builds what others consume. Its builder returns a contract digest of at most 300 tokens (signatures, paths, invariants); paste it into every downstream brief. If a later agent requests a contract change, resolve those requests first, then re-brief the remaining WUs.

5. **Brief each cluster** with:
   - the contract digest;
   - a pointer to `sh ~/.claude/delegate-kit/bin/dk partition show <Cn> --plan schedule.json`, which the agent runs first to get its assignment (primary files, hit lines, scoped test command, sibling clusters);
   - the commit tag `[Wn]`;
   - a read technique: `grep -n` to locate, `sed -n` line ranges to read.

   Send same-layer clusters in one message. Every spawned agent's `description` starts with its piece's `[Wn]` tag, e.g. `[W3] squash + guard`; that links a transcript to its piece, and `dk bench --plan` reads it. A `research` cluster has no tag. In worktree mode each cluster has a branch `dk/<run>/<Wn>` and a worktree; the brief names the path (`show <Cn>` prints it) and the executer works only there.

6. **Join (worktree mode).** simple-tasks can run both commands.
   - Before each layer: `dk partition worktrees --plan P --layer N --root DIR` (layer 0 from `base_sha`, later layers from the integration HEAD; idempotent).
   - After it: `dk partition join --plan P --layer N [--remove-worktrees]`. It cherry-picks each cluster's commits (`-x`) in order onto `dk/<run>/integration` and union-resolves conflicts in additive files. On an exclusive conflict it aborts that cluster and exits 1. History stays linear, so `check --after` and `squash` still work.
   - Handbacks (a change needed in a sibling's files, a contract-change request, a join that exited 1) become new WUs for fresh agents. Never resume.

7. **Verify, and re-partition the review.** One agent runs the full suite. It fixes only failures confined to a single cluster's primary files and at most 3 files, committed under the `[Wn]` of the piece it fixed; anything wider comes back as a new WU. When a bug-hunter sweep or other review produces findings, turn each real finding (or small group) into a `fix` WU and re-partition, rather than bundling them into a few big fix agents.

8. **Close.** simple-tasks runs `dk partition check --plan schedule.json --after` (attributes `base..HEAD` by tag; reports collisions, unplanned and untagged files), then `dk squash --plan schedule.json`. `dk bench <session-or-agent-jsonl>` shows per-agent tool calls and peak context; `dk bench <session> --plan schedule.json` prints estimated vs actual per piece. Keep the schedule path and each agent's status in `director-state.md` or your scratch notes.

9. **Calibrate.** After a partitioned run, `dk partition calibrate --bench <bench.json> --plan schedule.json` refits the estimate constants (`<bench.json>` is the output of `dk bench <session> --json`) and writes them to `~/.claude/delegate-kit/calibration.json`, which `dk partition plan` loads automatically. Recommended after every partitioned run.

10. **Measure.** `dk events --since YYYY-MM-DD` summarises the context meter's log. `dk bench --summary --since YYYY-MM-DD` totals runs, tool calls, peak context and cost per agent type across sessions.

Write-sets are a planning concept, not a lock: agents may read anywhere. They edit only their assigned files; a needed change in a sibling's file goes in the handback; a contract change is a request, not an edit.

Commits: in one checkout, executers share one git index (worktree clusters each have their own). Each stages explicit paths only and commits as `git commit -m "[Wn] <what>" -- <paths>`. A piece may span several commits and agents under one tag; `dk squash` folds each tag into a single commit at the end. Nobody hands shas around, and nothing pushed is ever rewritten.

When an executer returns `SIZE-HANDBACK`, spawn a fresh executer with its `remaining` list and the same `[Wn]` tag; never resume it. An agent that stopped at `maxTurns` returns no report; read `git log` and the tree for what landed and treat it the same way.

## Pipeline, don't batch

Wall-clock goes to waiting on phases. Gate each WU on the specific facts it needs, not on a whole research phase, and start it when those land.

- **Small questions.** One question per research agent; a dependent WU starts as soon as its own answer arrives.
- **Contract-first.** A builder or researcher returns a digest of at most 300 tokens; dependents start from it without waiting for the full build.
- **Worktrees for additive overlap.** When clusters share only additive files (docs, or registries declared additive such as a test list or script list), partition with `--isolation worktree`, spawn each executer in its cluster worktree, and join per layer (step 6). Exclusive conflicts come back as fix WUs.
- **Continuous review.** Spawn a bug-hunter on each WU's commit diff as it lands; findings become `fix` WUs.
- **Pinned snapshot.** Verify from `git archive <sha>` extracted to a scratch dir, so a suite run is not disturbed by agents still committing.
- **Docs last.** In worktree mode, build WUs leave README/SKILL edits to one docs WU after the join.
- **Who can wait.** A director running as a subagent cannot wait on background children (a worker's completion goes to the top-level session). Fine-grained pipelining needs a top-level orchestrator: the main agent or `claude --agent director`.

## Git guard

A plugin hook blocks these git commands for subagents; your own session is untouched.

- `stash`, `restore`, `clean`, `rebase`, `checkout`, `switch`, `filter-branch`
- `reset --hard` / `--merge`, `commit --amend`, `branch -D`
- `add -A` / `-u` / `--all` / `.` / `:/` / `*`
- every `git push`: plain, with a remote or refspec, chained, or behind a wrapper such as `sudo`, `timeout` or `env`

Subagents report `ready to push: <branch> @ <sha>` and the main session pushes, as a background Bash call (`run_in_background: true`); tell the user it is running, don't poll, then report the review verdict. Agents are told to report a block rather than work around it.

It is a guardrail against habitual commands, not a sandbox.

- It unquotes words the way bash does (`git \push`, `git $'push'`), scans `$(...)`, backticks, and the script argument of `sh -c` / `bash -c` / `eval` / `powershell -Command`, and covers the PowerShell tool.
- A quoted argument such as `grep "git push" docs/` is data and passes.
- Known gaps: heredoc bodies (`bash <<EOF` with a push inside), script files run by path (`powershell -File x.ps1`, `bash x.sh`), aliases, scripts that call git, and `python -c` with `subprocess`.

## Measurements behind the numbers

- **Unpartitioned executer.** One executer handed a whole stage (build a wrapper, migrate every provider, update callers, wire probes, run the suite) made 131 tool calls and peaked at 343k tokens of context in 25 minutes. It was not looping; it was scoped across too many areas.
- **Bundled fixes.** Four fix agents at 186-299k peak cost USD 20 of a USD 85 session.
- **Hand-split round.** An orchestrator split a round by hand; the estimates would have mis-sized both pieces, and the untagged agents made `bench --plan` join nothing, so calibration did nothing.
- **Orchestrator context.** One session peaked at 410k in the main agent for USD 11.22; another grew the main context 255k → 297k at about USD 0.10 per request near the end.
- **Director, small job.** On a small cross-module bug fix: 51k Fable tokens versus 204k inline (75% less) at ~12–30% more total spend, because there is no accumulated context to amortize.
- **Director, large jobs.** Across 1,233 sessions, a solo agent's median cost climbs from USD 0.05 to USD 0.67 per tool call as context grows 55k → 460k per turn (cache reads become ~80% of the bill); a director's stays near USD 0.06. Past ~35 tool calls, directing runs 6–10× cheaper per unit of work.
- **Director overheads.** ~2.9× wall clock. `/delegate-kit:run` from a normal session costs ~63% more than starting as the director; starting as the director works out ~39% cheaper.
