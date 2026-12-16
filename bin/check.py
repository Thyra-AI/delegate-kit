#!/usr/bin/env python3
"""Regression checks for the composed agent definitions.

Run after editing a template or compose.py:  python bin/check.py

Two properties matter enough to guard:

1. **Composition is deterministic.** Anthropic's prompt cache is content-keyed on
   a prefix, so a definition that differs between two composes turns a cheap cache
   read into a full cache write on every spawn. Nothing in a template may vary per
   run — no timestamps, no uuids, no template placeholders.

2. **The director stays tool-starved.** A fragment that omits `agents:` applies to
   every agent, so an ordinary user-authored integration can hand the director a
   file tool and silently void the one guarantee the feature is sold on. Composed
   with every integration enabled, `director` must still be exactly `Task, Agent`.

3. **No agent is left tool-less.** Measured on Claude Code 2.1.263: `tools: []`
   and `tools: ""` do NOT mean "no tools" — they resolve to every MCP tool in the
   environment, and an absent `tools:` line grants every built-in. A genuinely
   tool-less agent cannot be expressed; the harness refuses to spawn one. So an
   empty or missing grant is always a bug, never a way to say "none".

4. **The partition tooling ships whole.** The roster is eight agents including a
   `partitioner` with a real tools grant. Composing with `--home <tempdir>` (never the
   real ~/.claude) installs byte-equal copies of bin/{partition,bench,squash,events}.py plus a
   `dk` launcher, and that launcher runs. Each script answers `--help`.

5. **The executer size budget is wired.** The composed executer has `maxTurns: 150` and a one-line
   `hooks:` mapping with PreToolUse/PostToolUse/Stop commands whose interpreter and meter.py exist.

6. **The self-tests pass.** `bin/partition.py --selftest`, `bin/bench.py --selftest`, `bin/squash.py --selftest`, `hooks/meter.py --selftest`,
   `hooks/card.py --selftest` and `hooks/focus.py --selftest` pass.

7. **The git guard is wired.** `hooks/git_guard.py --selftest` passes, and
   `hooks/hooks.json` parses and points at a `hooks/git_guard.py` that exists.

8. **The card and the main meter are wired.** `hooks/card.md` is at most 250 tokens (estimated as
   ceil(characters / 3.5), deliberately pessimistic: English prose runs 3.5-4 characters per token and
   there is no tokenizer in the stdlib); `hooks/hooks.json` has SessionStart (`startup|clear|compact`),
   UserPromptSubmit and PostToolUse (`Agent|Task`) entries that run through the installed `dk hook`
   launcher (never the slow `python3 ... || python` form); the launcher's `hook` subcommand runs the
   card end to end from the exact hooks.json command, and is a silent no-op when setup has not run.
   Every new hook command is fail-open: no `exec`, ends in `|| exit 0`, and exits 0 even when the
   installed launcher is stale (a launcher that exits 2, as an older `dk` without `hook` does: a
   UserPromptSubmit hook exiting 2 would erase the user's prompt). With CLAUDE_CONFIG_DIR unset, the
   launcher's `hook` branch puts state next to the launcher, not under the user's home.

10. **Focus is wired.** `hooks/hooks.json` has exactly one Stop entry, which runs `dk hook focus stop`
   through the launcher and is fail-open; the launcher allowlist is `card|meter|focus`; compose
   installs a byte-equal `focus.py`; the Stop command is a silent no-op on a home without
   `focus.json`, and (end to end through the launcher) a started tracker with open steps blocks the
   stop; `--focus-auto off|open|always` merges only `focus.auto` into config.json and is sticky (no
   flag keeps it); no `skills/*/SKILL.md` contains a dollar sign (the harness mangles `$` in skill text).

9. **The director model is the user's pick, and it sticks.** A plain compose pins the director to
   `fable`; `--director-model opus` pins it to `opus`; a later compose into the same directory with
   no flag keeps `opus` (re-running setup to change integrations must not reset it).

Everything above is the Claude host. `--host kimchi` checks what `compose.py --host kimchi` writes against
KIMCHI_AGENTS below; the default runs both. `--live` also starts the installed Kimchi against a fake
local model and checks the tools each composed agent really gets, then installs into an empty HOME and
checks the guard, the skill and the run prompt there (no real model; it needs Kimchi installed, so it never
runs by default).
"""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates" / "agents"
EXPECTED_AGENTS = 8
SCRIPTS = ("partition", "bench", "squash", "events")
# things whose value would differ between two composes
VOLATILE = re.compile(r"\{\{|\$\{|%\(|\buuid\b|\bdatetime\b|\btime\.time\b|<timestamp>", re.I)

failures = []
skipped = []  # checks that could not run here; a skip is never a pass (see --allow-skip)


def all_integrations():
    """Every fragment on disk, so the splice path is actually exercised."""
    d = ROOT / "integrations"
    return ",".join(sorted(p.stem for p in d.glob("*.md"))) if d.is_dir() else ""


def compose_into(outdir, enable=None):
    cmd = [sys.executable, str(ROOT / "bin" / "compose.py"), "--out", str(outdir)]
    if enable:
        cmd += ["--enable", enable]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        failures.append("compose.py exited %d:\n%s" % (r.returncode, r.stderr.strip()))
    return sorted(Path(outdir).glob("*.md"))


def director_model(outdir):
    text = (Path(outdir) / "director.md").read_text(encoding="utf-8")
    m = re.search(r"^model:\s*(\S+)\s*$", text.split("---", 2)[1], re.M)
    return m.group(1) if m else None


def check_director_model():
    compose = [sys.executable, str(ROOT / "bin" / "compose.py")]
    with tempfile.TemporaryDirectory() as d:
        steps = [([], "fable"), (["--director-model", "opus"], "opus"), ([], "opus"),
                 (["--director-model", "fable"], "fable")]
        for extra, want in steps:
            r = subprocess.run(compose + ["--out", d] + extra, capture_output=True, text=True)
            if r.returncode != 0:
                failures.append("compose.py %s exited %d: %s" % (extra, r.returncode, r.stderr.strip()))
                return
            got = director_model(d)
            if got != want:
                failures.append("compose %s pinned the director to %r, expected %r" % (extra or "(no flag)", got, want))
                return
        r = subprocess.run(compose + ["--out", d, "--director-model", "haiku"], capture_output=True, text=True)
        if r.returncode == 0:
            failures.append("compose accepted --director-model haiku; only fable/opus are allowed")


def run_py(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)


def check_roster(composed):
    names = sorted(p.stem for p in composed)
    if len(names) != EXPECTED_AGENTS:
        failures.append("roster has %d agents (%s), expected %d"
                        % (len(names), ", ".join(names), EXPECTED_AGENTS))
    part = [p for p in composed if p.stem == "partitioner"]
    if not part:
        failures.append("partitioner was not composed")
        return
    head = part[0].read_text(encoding="utf-8").split("---", 2)
    m = re.search(r"^tools:(.*)$", head[1] if len(head) > 2 else "", re.M)
    if not m or not [t for t in m.group(1).split(",") if t.strip()]:
        failures.append("partitioner has an empty or missing tools list")


def flow_balanced(text):
    """True when every `[`/`{` in a one-line YAML flow value closes in order, ignoring single-quoted
    scalars (`''` is an escaped quote) and double-quoted scalars (backslash escapes)."""
    stack, i, n = [], 0, len(text)
    pairs = {"]": "[", "}": "{"}
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if c == "\"" and text[j] == "\\":
                    j += 2
                    continue
                if text[j] == c:
                    if c == "'" and text[j + 1:j + 2] == "'":
                        j += 2
                        continue
                    break
                j += 1
            else:
                return False  # unterminated quote
            i = j
        elif c in "[{":
            stack.append(c)
        elif c in pairs:
            if not stack or stack.pop() != pairs[c]:
                return False
        i += 1
    return not stack


def sh_unescape(text):
    """Undo compose.sh_dq: a backslash before a backslash, dollar, backtick or double quote is dropped."""
    out, k = [], 0
    while k < len(text):
        if text[k] == "\\" and k + 1 < len(text) and text[k + 1] in '\\$`"':
            k += 1
        out.append(text[k])
        k += 1
    return "".join(out)


def check_executer_budget(home):
    """The composed executer carries maxTurns 150 and the one-line size-meter hooks, and every path
    the hook commands name exists in the throwaway home (or is the interpreter running this)."""
    path = home / "agents" / "executer.md"
    fm = path.read_text(encoding="utf-8").split("---", 2)[1] if path.is_file() else ""
    if not re.search(r"^maxTurns:\s*150\s*$", fm, re.M):
        failures.append("composed executer lacks `maxTurns: 150`")
    lines = [ln for ln in fm.splitlines() if ln.startswith("hooks:")]
    if len(lines) != 1:
        failures.append("composed executer has %d one-line `hooks:` entries, expected 1" % len(lines))
        return []
    line = lines[0]
    value = line[len("hooks:"):].strip()
    if not value.startswith("{") or not value.endswith("}") or not flow_balanced(value):
        failures.append("executer hooks line is not a balanced one-line flow mapping: %s" % line)
    try:
        import yaml  # optional: when PyYAML is around, require the line to really parse
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            doc = yaml.safe_load(value)
            if not (isinstance(doc, dict) and {"PreToolUse", "PostToolUse", "Stop"} <= set(doc)):
                failures.append("executer hooks line parsed but lacks PreToolUse/PostToolUse/Stop: %s" % line)
        except yaml.YAMLError as exc:
            failures.append("executer hooks line is not valid YAML: %s" % exc)
    if "${" in line:
        failures.append("executer hooks line contains `${`: %s" % line)
    for event in ("PreToolUse", "PostToolUse", "Stop"):
        if event + ": [" not in line:
            failures.append("executer hooks line lacks %s" % event)
    for flag in ("--gate", "--cleanup"):
        if line.count(flag) != 1:
            failures.append("executer hooks line should carry %s exactly once" % flag)
    cmds = [c.replace("''", "'") for c in re.findall(r"command: '((?:[^']|'')*)'", line)]
    if len(cmds) != 3:
        failures.append("executer hooks line has %d commands, expected 3" % len(cmds))
    meter = (home / "delegate-kit" / "bin" / "meter.py").as_posix()
    for cmd in cmds:
        m = re.match(r'"((?:[^"\\]|\\.)+)" -S "((?:[^"\\]|\\.)+)" --role executer', cmd)
        if not m:
            failures.append("executer hook command is not `\"<python>\" -S \"<meter>\" --role executer`: %s" % cmd)
            continue
        py, mp = sh_unescape(m.group(1)), sh_unescape(m.group(2))
        if not Path(py).is_file():
            failures.append("executer hook interpreter does not exist: %s" % py)
        if mp != meter or not Path(mp).is_file():
            failures.append("executer hook meter path is wrong or missing: %s (want %s)" % (mp, meter))
        if not cmd.rstrip().endswith("|| exit 0") or re.search(r"\bexec\b", cmd):
            failures.append("executer hook command is not fail-open (no `exec`, must end in `|| exit 0`): %s" % cmd)
    return cmds


def check_executer_fail_open(cmds, sh):
    """Run every rendered executer hook command with the meter script gone, and with the interpreter
    gone: each must exit 0 (exit 2 would block every PreToolUse call / keep a Stop agent running)."""
    with tempfile.TemporaryDirectory() as empty:
        gone = (Path(empty) / "missing" / "meter.py").as_posix()
        for cmd in cmds:
            m = re.match(r'"((?:[^"\\]|\\.)+)" -S "((?:[^"\\]|\\.)+)"', cmd)
            if not m:
                continue  # already reported
            for what, broken in (("meter.py", cmd.replace(m.group(2), gone, 1)),
                                 ("interpreter", cmd.replace(m.group(1), gone + ".exe", 1))):
                r = subprocess.run([sh, "-c", broken], input="{}", capture_output=True, text=True)
                if r.returncode != 0:
                    failures.append("executer hook with missing %s must exit 0 (rc %d): %s"
                                    % (what, r.returncode, broken[-60:]))


CARD_MAX_TOKENS = 250
CHARS_PER_TOKEN = 3.5


def card_tokens(text):
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def hook_commands(event):
    """-> [(matcher or None, command)] for one event of hooks/hooks.json ([] if absent or unparsable)."""
    try:
        doc = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        return [(e.get("matcher"), h.get("command", "")) for e in doc["hooks"].get(event, [])
                for h in e.get("hooks", [])]
    except (OSError, ValueError, AttributeError, KeyError):
        return []


def check_card_and_main_hooks():
    card = ROOT / "hooks" / "card.md"
    if not card.is_file():
        failures.append("hooks/card.md is missing")
    else:
        n = card_tokens(card.read_text(encoding="utf-8").strip())
        if n > CARD_MAX_TOKENS:
            failures.append("hooks/card.md is ~%d tokens (ceil(chars/%s)), limit %d" % (n, CHARS_PER_TOKEN, CARD_MAX_TOKENS))
    for ev, want_matcher, needle in (
        ("SessionStart", "startup|clear|compact", "hook card"),
        ("UserPromptSubmit", None, "hook meter --role main"),
        ("PostToolUse", "Agent|Task", "hook meter --role main"),
    ):
        got = hook_commands(ev)
        if len(got) != 1:
            failures.append("hooks.json %s has %d entries, expected 1" % (ev, len(got)))
            continue
        matcher, cmd = got[0]
        if matcher != want_matcher:
            failures.append("hooks.json %s matcher is %r, expected %r" % (ev, matcher, want_matcher))
        if needle not in cmd or "delegate-kit/bin/dk" not in cmd:
            failures.append("hooks.json %s should run `dk %s`: %s" % (ev, needle, cmd))
        if "python" in cmd:
            failures.append("hooks.json %s must route through the dk launcher, not python directly: %s" % (ev, cmd))
        if "${" in cmd:
            failures.append("hooks.json %s command contains `${`: %s" % (ev, cmd))
        if re.search(r"\bexec\b", cmd) or not cmd.rstrip().endswith("|| exit 0"):
            failures.append("hooks.json %s command is not fail-open (no `exec`, must end in `|| exit 0`): %s" % (ev, cmd))
    stop = hook_commands("Stop")
    if len(stop) != 1:
        failures.append("hooks.json Stop has %d entries, expected exactly 1 (the focus gate)" % len(stop))
    else:
        matcher, cmd = stop[0]
        if matcher is not None:
            failures.append("hooks.json Stop should have no matcher, got %r" % matcher)
        if "hook focus stop" not in cmd or "delegate-kit/bin/dk" not in cmd:
            failures.append("hooks.json Stop should run `dk hook focus stop`: %s" % cmd)
        if "python" in cmd or "${" in cmd:
            failures.append("hooks.json Stop must route through the dk launcher (no python, no `${`): %s" % cmd)
        if re.search(r"\bexec\b", cmd) or not cmd.rstrip().endswith("|| exit 0"):
            failures.append("hooks.json Stop command is not fail-open (no `exec`, must end in `|| exit 0`): %s" % cmd)
    pre = hook_commands("PreToolUse")
    if [m for m, _ in pre] != ["Bash|PowerShell"] or "hooks/git_guard.py" not in pre[0][1]:
        failures.append("hooks.json PreToolUse should be exactly the Bash|PowerShell git_guard entry")
    elif not pre[0][1].rstrip().endswith("|| exit 0"):
        failures.append("hooks.json git_guard command is not fail-open (must end in `|| exit 0`): %s" % pre[0][1])


def check_hook_launcher(home, dk):
    """Run the exact hooks.json commands against the throwaway home (and against an empty one)."""
    sh = shutil.which("sh")
    if not sh:
        return  # check_install already recorded the skip
    cmds = {ev: hook_commands(ev) for ev in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")}
    if not all(cmds.values()):
        return  # already reported
    card_cmd, meter_cmd = cmds["SessionStart"][0][1], cmds["UserPromptSubmit"][0][1]
    payload = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "session_id": "chk"})
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home))

    def run(cmd, env, stdin):
        return subprocess.run([sh, "-c", cmd], input=stdin, capture_output=True, text=True, env=env)

    r = run(card_cmd, env, payload)
    try:
        ctx = json.loads(r.stdout)["hookSpecificOutput"]
        ok = ctx["hookEventName"] == "SessionStart" and ctx["additionalContext"] == (ROOT / "hooks" / "card.md").read_text(encoding="utf-8").strip()
    except (ValueError, KeyError, TypeError):
        ok = False
    if r.returncode != 0 or not ok:
        failures.append("hooks.json SessionStart command did not emit the card (rc %d): %s" % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
    r = run(meter_cmd, env, json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "chk"}))
    if r.returncode != 0 or r.stdout.strip():
        failures.append("hooks.json UserPromptSubmit command should be a silent no-op without a transcript (rc %d): %s"
                        % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
    check_focus_stop(home, cmds, env, run)
    with tempfile.TemporaryDirectory() as stale:  # a stale launcher (older dk, no `hook`) exits 2: still exit 0
        fake = Path(stale) / "delegate-kit" / "bin" / "dk"
        fake.parent.mkdir(parents=True)
        fake.write_bytes(b"#!/bin/sh\necho dk: unknown command hook >&2\nexit 2\n")
        for ev, entries in cmds.items():
            r = run(entries[0][1], dict(os.environ, CLAUDE_CONFIG_DIR=stale), payload)
            if r.returncode != 0 or r.stdout:
                failures.append("hooks.json %s command must exit 0 with a stale launcher that exits 2 (rc %d): %s"
                                % (ev, r.returncode, (r.stdout + r.stderr).strip()[:300]))
    with tempfile.TemporaryDirectory() as bare:  # CLAUDE_CONFIG_DIR unset: state lands next to the launcher
        shutil.copytree(home / "delegate-kit", Path(bare) / "delegate-kit")
        (Path(bare) / "delegate-kit" / "config.json").unlink(missing_ok=True)  # defaults: the main meter is on
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
        env.update(HOME=bare + "-home", USERPROFILE=bare + "-home")
        compact = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "session_id": "d2chk"})
        r = subprocess.run([sh, (Path(bare) / "delegate-kit" / "bin" / "dk").as_posix(), "hook", "meter", "--role", "main"],
                           input=compact, capture_output=True, text=True, env=env)
        if r.returncode != 0 or not (Path(bare) / "delegate-kit" / "state" / "main-d2chk.json").is_file():
            failures.append("dk hook with CLAUDE_CONFIG_DIR unset should keep state beside the launcher (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
        for junk in ("bogus", "card"):  # unknown hook name / hook script crash path: still exit 0
            r = subprocess.run([sh, (Path(bare) / "delegate-kit" / "bin" / "dk").as_posix(), "hook", junk],
                               input="not json", capture_output=True, text=True, env=env)
            if r.returncode != 0:
                failures.append("dk hook %s must exit 0 (rc %d)" % (junk, r.returncode))
    with tempfile.TemporaryDirectory() as empty:  # setup never ran: fail-open, no output, exit 0
        for cmd in (card_cmd, meter_cmd, cmds["Stop"][0][1]):
            r = run(cmd, dict(os.environ, CLAUDE_CONFIG_DIR=empty), payload)
            if r.returncode != 0 or r.stdout or r.stderr:
                failures.append("hook command is not a silent no-op before setup (rc %d): %s"
                                % (r.returncode, (r.stdout + r.stderr).strip()[:300]))


FOCUS_MD = ("# FOCUS\n## Done when\n- `ok` passes\n## Plan\n- [>] 1. do a\n"
            '- [ ] LAST. Check every "Done when" line; evidence = proof for each\n'
            "## Now\ndo a\n## Parked\n## Failures\n## Ask\n")


def check_focus_stop(home, cmds, env, run):
    """The exact hooks.json Stop command, end to end against the throwaway home: silent without
    focus.json, blocks while a started tracker has open steps."""
    stop_cmd, meter_cmd = cmds["Stop"][0][1], cmds["UserPromptSubmit"][0][1]
    with tempfile.TemporaryDirectory() as proj:
        env = dict(env, CLAUDE_PROJECT_DIR=proj)
        stop_payload = json.dumps({"hook_event_name": "Stop", "session_id": "fchk", "cwd": proj})
        r = run(stop_cmd, env, stop_payload)
        if r.returncode != 0 or r.stdout.strip() or r.stderr.strip():
            failures.append("hooks.json Stop command should be a silent no-op without focus.json (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
        prompt = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "fchk", "cwd": proj,
                             "prompt": "/delegate-kit:focus check the wiring"})
        r = run(meter_cmd, env, prompt)
        try:
            ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
        except (ValueError, KeyError, TypeError):
            ctx = ""
        if r.returncode != 0 or "[FOCUS]" not in ctx or "check the wiring" not in ctx:
            failures.append("meter UserPromptSubmit command did not start focus for /delegate-kit:focus (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
            return
        (Path(proj) / ".delegate-kit" / "focus.md").write_text(FOCUS_MD, encoding="utf-8")
        r = run(stop_cmd, env, stop_payload)
        try:
            ok = json.loads(r.stdout)["decision"] == "block"
        except (ValueError, KeyError, TypeError):
            ok = False
        if r.returncode != 0 or not ok:
            failures.append("hooks.json Stop command should block while focus steps are open (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:300]))
        r = run(stop_cmd, env, json.dumps({"hook_event_name": "Stop", "session_id": "other", "cwd": proj}))
        if r.returncode != 0 or r.stdout.strip():
            failures.append("hooks.json Stop command must not block a session that does not own the tracker")


def check_focus_auto():
    """--focus-auto merges only focus.auto into config.json and is sticky."""
    compose = [sys.executable, str(ROOT / "bin" / "compose.py")]
    with tempfile.TemporaryDirectory() as home:
        cfg = Path(home) / "delegate-kit" / "config.json"

        def go(*extra):
            return subprocess.run(compose + ["--home", home, "--enable", ""] + list(extra),
                                  capture_output=True, text=True)

        def auto():
            try:
                return json.loads(cfg.read_text(encoding="utf-8")).get("focus", {}).get("auto")
            except (OSError, ValueError, AttributeError):
                return "<unreadable>"

        r = go()
        if r.returncode != 0 or auto() != "off":
            failures.append("a plain compose should leave focus.auto at the default 'off', got %r" % auto())
            return
        cfg.write_text('{"meter": {"main": {"enabled": false}}, "focus": {"stale_warn": 3}}', encoding="utf-8")
        r = go("--focus-auto", "open")
        doc = json.loads(cfg.read_text(encoding="utf-8")) if cfg.is_file() else {}
        if r.returncode != 0 or doc != {"meter": {"main": {"enabled": False}}, "focus": {"stale_warn": 3, "auto": "open"}}:
            failures.append("--focus-auto open must merge only focus.auto: %s %s" % (r.stderr.strip()[:200], doc))
        r = go()
        if r.returncode != 0 or auto() != "open":
            failures.append("--focus-auto is not sticky: a compose without the flag changed focus.auto to %r" % auto())
        r = go("--focus-auto", "always")
        if r.returncode != 0 or auto() != "always":
            failures.append("--focus-auto always did not take effect (got %r)" % auto())
        if go("--focus-auto", "sometimes").returncode == 0:
            failures.append("compose accepted --focus-auto sometimes")
        cfg.unlink()
        r = go("--focus-auto", "open")
        if r.returncode != 0 or auto() != "open":
            failures.append("--focus-auto should create config.json when absent (got %r)" % auto())


def check_install():
    """Compose into a throwaway --home and exercise what lands there."""
    with tempfile.TemporaryDirectory() as home:
        r = run_py(ROOT / "bin" / "compose.py", "--home", home, "--enable", "")
        if r.returncode != 0:
            failures.append("compose.py --home exited %d:\n%s" % (r.returncode, r.stderr.strip()))
            return
        dest = Path(home) / "delegate-kit" / "bin"
        for name in SCRIPTS:
            src, got = ROOT / "bin" / (name + ".py"), dest / (name + ".py")
            if not got.is_file():
                failures.append("compose did not install %s" % got.name)
            elif got.read_bytes() != src.read_bytes():
                failures.append("installed %s differs from bin/%s" % (got.name, src.name))
        meter_src, meter_got = ROOT / "hooks" / "meter.py", dest / "meter.py"
        if not meter_got.is_file():
            failures.append("compose did not install meter.py")
        elif meter_got.read_bytes() != meter_src.read_bytes():
            failures.append("installed meter.py differs from hooks/meter.py")
        if (dest / "meter_selftest.py").exists():
            failures.append("compose installed meter_selftest.py (dev/CI only; runtime gets meter.py alone)")
        exec_cmds = check_executer_budget(Path(home))
        for name in ("card.py", "card.md", "focus.py", "kitdir.py"):
            src, got = ROOT / "hooks" / name, dest / name
            if not got.is_file():
                failures.append("compose did not install %s" % name)
            elif got.read_bytes() != src.read_bytes():
                failures.append("installed %s differs from hooks/%s" % (name, name))
        cfg = Path(home) / "delegate-kit" / "config.json"
        try:
            defaults = json.loads(cfg.read_text(encoding="utf-8"))
            if not (defaults.get("card", {}).get("enabled") is True
                    and defaults["meter"]["main"]["delegate_at"] == 200000
                    and defaults["meter"]["executer"]["stop_tokens"] == 150000):
                failures.append("compose wrote config.json with unexpected defaults")
        except (OSError, ValueError, KeyError) as exc:
            failures.append("compose did not write a valid config.json: %s" % exc)
        else:
            cfg.write_text('{"meter": {"main": {"enabled": false}}}', encoding="utf-8")
            r = run_py(ROOT / "bin" / "compose.py", "--home", home, "--enable", "")
            if r.returncode != 0 or cfg.read_text(encoding="utf-8") != '{"meter": {"main": {"enabled": false}}}':
                failures.append("compose overwrote an existing config.json")
        dk = dest / "dk"
        if not dk.is_file():
            failures.append("compose did not write the dk launcher")
            return
        sh = shutil.which("sh")
        if not sh:
            skipped.append("`sh` not on PATH: the dk launcher, hook launcher and executer fail-open run checks did not run")
            return
        if "card|meter|focus" not in dk.read_text(encoding="utf-8"):
            failures.append("dk launcher's hook allowlist should be card|meter|focus")
        check_executer_fail_open(exec_cmds, sh)
        r = subprocess.run([sh, dk.as_posix(), "partition", "--help"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            failures.append("`sh dk partition --help` exited %d:\n%s"
                            % (r.returncode, (r.stderr or r.stdout).strip()))
        check_hook_launcher(Path(home), dk)


def check_scripts_and_guard():
    for name in SCRIPTS:
        r = run_py(ROOT / "bin" / (name + ".py"), "--help")
        if r.returncode != 0:
            failures.append("bin/%s.py --help exited %d:\n%s"
                            % (name, r.returncode, r.stderr.strip()))
    for sub in ("worktrees", "join"):  # parallel-isolation subcommands (selftests run via partition --selftest)
        r = run_py(ROOT / "bin" / "partition.py", sub, "--help")
        if r.returncode != 0:
            failures.append("partition.py %s --help exited %d:\n%s" % (sub, r.returncode, r.stderr.strip()))
    r = run_py(ROOT / "hooks" / "git_scan.py", "--selftest")
    if r.returncode != 0:
        failures.append("git_scan.py --selftest failed:\n%s" % (r.stdout + r.stderr).strip())
    guard = ROOT / "hooks" / "git_guard.py"
    if not guard.is_file():
        failures.append("hooks/git_guard.py is missing")
    else:
        r = run_py(guard, "--selftest")
        if r.returncode != 0:
            failures.append("git_guard.py --selftest failed:\n%s"
                            % (r.stdout + r.stderr).strip())
    for name in ("partition", "bench", "squash"):
        r = run_py(ROOT / "bin" / ("%s.py" % name), "--selftest")
        if r.returncode != 0:
            failures.append("%s.py --selftest failed:\n%s"
                            % (name, (r.stdout + r.stderr).strip()))
    meter = ROOT / "hooks" / "meter.py"
    if not meter.is_file():
        failures.append("hooks/meter.py is missing")
    else:
        r = run_py(meter, "--selftest")
        if r.returncode != 0:
            failures.append("meter.py --selftest failed:\n%s" % (r.stdout + r.stderr).strip())
    card = ROOT / "hooks" / "card.py"
    if not card.is_file():
        failures.append("hooks/card.py is missing")
    else:
        r = run_py(card, "--selftest")
        if r.returncode != 0:
            failures.append("card.py --selftest failed:" + chr(10) + "%s" % (r.stdout + r.stderr).strip())
    focus = ROOT / "hooks" / "focus.py"
    if not focus.is_file():
        failures.append("hooks/focus.py is missing")
    else:
        r = run_py(focus, "--selftest")
        if r.returncode != 0:
            failures.append("focus.py --selftest failed:" + chr(10) + "%s" % (r.stdout + r.stderr).strip())
    for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
        if "$" in skill.read_text(encoding="utf-8"):
            failures.append("%s contains a dollar sign (the harness mangles `$` in skill text)" % skill.relative_to(ROOT))
    manifest = ROOT / "hooks" / "hooks.json"
    try:
        text = manifest.read_text(encoding="utf-8")
        json.loads(text)
    except (OSError, ValueError) as exc:
        failures.append("hooks/hooks.json does not parse: %s" % exc)
        return
    if "hooks/git_guard.py" not in text:
        failures.append("hooks/hooks.json does not reference hooks/git_guard.py")


def check_bench_summary():
    """`bench --summary` on synthetic transcripts holding a forked copy (a second session file that
    re-writes the parent's lines, plus its own new response) and a compaction boundary: the copy must
    not double-count requests, tool calls or cost, and --since / --project must narrow the result."""
    def asst(mid, ts, tokens_in, out, tools=(), side=False):
        rec = {"type": "assistant", "timestamp": ts, "isSidechain": side,
               "message": {"id": mid, "model": "claude-sonnet-x", "stop_reason": "end_turn",
                           "usage": {"input_tokens": tokens_in, "output_tokens": out},
                           "content": [{"type": "tool_use", "id": t, "name": n, "input": {"k": t}}
                                       for t, n in tools]}}
        return rec
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-03-02T10:01:30Z",
                "compactMetadata": {"trigger": "auto", "preTokens": 9, "postTokens": 1}}
    m1 = asst("m1", "2026-03-02T10:01:00Z", 1000, 50, [("t1", "Agent"), ("t2", "Bash")])
    parent = [m1, m1, boundary,  # a response written twice (split line)
              asst("m3", "2026-03-02T10:02:00Z", 3000, 20, [("t3", "Read")]),
              asst("s9", "2026-03-02T10:02:30Z", 9999, 9, [("t9", "Bash")], side=True)]
    child = [asst("a1", "2026-03-02T10:01:10Z", 500, 10, [("b1", "Bash")], side=True),
             asst("a2", "2026-03-02T10:01:20Z", 700, 10, side=True)]
    fork = parent + [asst("m4", "2026-03-02T10:03:00Z", 4000, 5, [("t4", "Bash")])]

    def put(path, recs):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        pa, pb = home / "projects" / "proj-a", home / "projects" / "proj-b"
        for sid in ("S1", "S2"):  # S2 is the fork: same history, same subagent run, one new response
            put(pa / (sid + ".jsonl"), parent if sid == "S1" else fork)
            put(pa / sid / "subagents" / "agent-a1.jsonl", child)
            (pa / sid / "subagents" / "agent-a1.meta.json").write_text(
                json.dumps({"agentType": "executer", "description": "[W1] x", "toolUseId": "t1"}), encoding="utf-8")
        put(pb / "B1.jsonl", [asst("ob", "2026-01-01T00:00:00Z", 100, 1, [("o1", "Bash")]),
                              asst("nb", "2026-03-05T00:00:00Z", 100, 1, [("n1", "Bash")])])
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home))

        def summary(*extra):
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--json", *extra],
                               capture_output=True, text=True, env=env, timeout=60)
            if r.returncode != 0:
                failures.append("bench --summary %s exited %d:\n%s" % (" ".join(extra), r.returncode, r.stderr.strip()))
                return None
            return json.loads(r.stdout)
        a = summary("--since", "2026-03-01", "--project", "proj-a")
        if a:
            main, ex = a["main"], a["by_type"].get("executer", {})
            want = [("main requests", main["requests"], 3), ("main tool calls", main["tool_calls"], 4),
                    ("executer requests", ex.get("requests"), 2), ("executer tool calls", ex.get("tool_calls"), 1),
                    ("executer runs", ex.get("runs"), 1), ("main peak p50", main["peak_p50"], 3000),
                    ("main peak p90", main["peak_p90"], 3800), ("executer peak", ex.get("peak_p50"), 700),
                    ("total requests", a["total"]["requests"], 5), ("duplicate requests", a["duplicates_removed"]["requests"], 4),
                    ("duplicate tool calls", a["duplicates_removed"]["tool_calls"], 4)]
            for name, got, exp in want:
                if got != exp:
                    failures.append("bench --summary forked-duplicate case: %s = %r, expected %r" % (name, got, exp))
            if abs(a["total"]["cost"] - 0.01935) > 1e-9:
                failures.append("bench --summary cost %r, expected 0.01935 (a forked copy was double-counted)"
                                % a["total"]["cost"])
        both = summary("--since", "2026-03-01")
        if both and both["main"]["requests"] != 4:
            failures.append("bench --summary over all projects: %r main requests, expected 4" % both["main"]["requests"])
        late = summary("--since", "2026-03-04")
        if late and (late["main"]["requests"], late["workers"]["requests"]) != (1, 0):
            failures.append("bench --summary --since 2026-03-04 kept older requests: %r" % (late["main"],))
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--since", "2026-03-01"],
                           capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0 or "TOTAL" not in r.stdout:
            failures.append("bench --summary text output failed (%d):\n%s" % (r.returncode, (r.stdout + r.stderr).strip()))
    # unfinalized-output estimate flag, mixed aware/naive timestamps, and a malformed transcript file
    def unfin(mid, ts, chars):
        return {"type": "assistant", "timestamp": ts,
                "message": {"id": mid, "model": "claude-sonnet-x", "usage": {"input_tokens": 10, "output_tokens": 2},
                            "content": [{"type": "text", "text": "x" * chars}]}}
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        pc = home / "projects" / "proj-c"
        pc.mkdir(parents=True)
        recs = [unfin("u1", "2026-03-02T10:00:00Z", 1000), unfin("u2", "2026-03-02T10:00:05", 500)]
        (pc / "C1.jsonl").write_text("\n".join(json.dumps(x) for x in recs) + "\n", encoding="utf-8")
        bad = unfin("bad", "2026-03-02T10:00:09Z", 10)
        bad["message"]["usage"]["input_tokens"] = "not-a-number"
        (pc / "C2.jsonl").write_text(json.dumps(bad) + "\n", encoding="utf-8")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home))
        cmd = [sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--since", "2026-03-01"]
        r = subprocess.run(cmd + ["--json"], capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0:
            failures.append("bench --summary with mixed naive/aware timestamps or a bad file exited %d:\n%s"
                            % (r.returncode, r.stderr.strip()))
        else:
            t = json.loads(r.stdout)
            got = (t["total"]["requests"], t["total"]["unfinalized_requests"], t["total"]["output_estimated"],
                   t["total"]["output"], t["files_skipped"])
            if got != (2, 2, 600, 600, 1):
                failures.append("bench --summary estimate/skip case: (requests, unfinalized, estimated, output, "
                                "skipped) = %r, expected (2, 2, 600, 600, 1)" % (got,))
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0 or "~600" not in r.stdout or "unfinalized responses: 2" not in r.stdout \
                or "1 transcript file(s) skipped" not in r.stdout:
            failures.append("bench --summary text lacks the ~ estimate flag / unfinalized total / skipped notice (%d):\n%s"
                            % (r.returncode, (r.stdout + r.stderr).strip()))



def check_serena_fragment():
    """The Serena fragment must carry the exact 1.5.3 parameter names that agents
    habitually get wrong, the activation step, and must not send agents to
    initial_instructions (the fragment carries the essentials)."""
    path = ROOT / "integrations" / "serena.md"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    for needle in ("name_path_pattern", "recursive", "activate_project"):
        if needle not in text:
            failures.append("integrations/serena.md lacks `%s`" % needle)
    head, _, body = text.partition("\n---\n")
    for line in body.splitlines():
        low = line.lower()
        if "initial_instructions" in low and not re.search("never|don't|do not", low):
            failures.append("integrations/serena.md tells agents to use initial_instructions: %r"
                            % line.strip()[:80])
    if "initial_instructions" in head:
        failures.append("integrations/serena.md grants the initial_instructions tool")


def check_events():
    """`dk events` summarises a synthetic events.jsonl, directly and through the installed launcher."""
    rows = [{"ts": "2026-10-01T10:00:00Z", "role": "main", "level": "delegate", "context": 210000, "calls": 3},
            {"ts": "2026-10-02T10:00:00Z", "role": "executer", "level": "L1", "context": 1, "calls": 40},
            {"ts": "2026-10-02T11:00:00Z", "role": "executer", "level": "L2", "context": 2, "calls": 60}]

    def verify(r, label):
        try:
            out = json.loads(r.stdout)
        except ValueError:
            failures.append("%s did not print JSON (rc %d): %s" % (label, r.returncode, (r.stdout + r.stderr).strip()[:300]))
            return
        if (r.returncode != 0 or out.get("total") != 3 or len(out.get("last", [])) != 2
                or out.get("by_role") != {"executer": 2, "main": 1}
                or out.get("by_day", {}).get("2026-10-02") != 2 or out.get("skipped") != 1):
            failures.append("%s summarised the synthetic log wrongly: %s" % (label, r.stdout.strip()[:300]))

    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "events.jsonl"
        log.write_text("\n".join(json.dumps(x) for x in rows) + "\ngarbage\n", encoding="utf-8")
        verify(run_py(ROOT / "bin" / "events.py", "--file", log, "--json", "--last", "2"), "events.py --json")
        r = run_py(ROOT / "bin" / "events.py", "--file", log, "--json", "--since", "2026-10-02")
        try:
            since_total = json.loads(r.stdout).get("total")
        except ValueError:
            since_total = None
        if r.returncode != 0 or since_total != 2:
            failures.append("events.py --since did not filter by day: %s" % (r.stdout + r.stderr).strip()[:300])
        if run_py(ROOT / "bin" / "events.py", "--since", "yesterday").returncode != 2:
            failures.append("events.py accepted a malformed --since")
        r = run_py(ROOT / "bin" / "events.py", "--file", log, "--json", "--since", "2026-10-2")
        try:
            unpadded = (json.loads(r.stdout).get("total"), json.loads(r.stdout).get("since"))
        except ValueError:
            unpadded = None
        if r.returncode != 0 or unpadded != (2, "2026-10-02"):
            failures.append("events.py --since 2026-10-2 was not normalised/compared as a date: %s"
                            % (r.stdout + r.stderr).strip()[:300])
        r = run_py(ROOT / "bin" / "events.py", "--file", d)
        if r.returncode == 0 or "cannot read" not in r.stderr:
            failures.append("events.py reported a directory --file as a clean read (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:200]))
        with tempfile.TemporaryDirectory() as cfg:
            state = Path(cfg) / "delegate-kit" / "state"
            state.mkdir(parents=True)
            (state / "events.jsonl").write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            env = dict(os.environ, CLAUDE_CONFIG_DIR=cfg)
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "events.py"), "--json"],
                               capture_output=True, text=True, env=env)
            try:
                from_cfg = json.loads(r.stdout).get("total")
            except ValueError:
                from_cfg = None
            if r.returncode != 0 or from_cfg != 3:
                failures.append("events.py run from the repo bin/ ignored $CLAUDE_CONFIG_DIR/delegate-kit: %s"
                                % (r.stdout + r.stderr).strip()[:300])
        if run_py(ROOT / "bin" / "events.py", "--selftest").returncode != 0:
            failures.append("events.py --selftest failed")
        sh = shutil.which("sh")
        if not sh:
            return  # already recorded as skipped by check_install
        with tempfile.TemporaryDirectory() as home:
            if run_py(ROOT / "bin" / "compose.py", "--home", home, "--enable", "").returncode != 0:
                return  # compose failure is reported by check_install
            state = Path(home) / "delegate-kit" / "state"
            state.mkdir(parents=True, exist_ok=True)
            (state / "events.jsonl").write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            dk = Path(home) / "delegate-kit" / "bin" / "dk"
            r = subprocess.run([sh, dk.as_posix(), "events", "--json", "--last", "2"],
                               capture_output=True, text=True)
            verify(r, "`sh dk events --json`")


# What each composed agent must be on Kimchi:
# (tools, blocked tools, model, thinking, max_turns), composed with no integrations.
KIMCHI_WEB = {"web_fetch", "web_search"}
KIMCHI_AGENTS = {
    "super-thinker": (None, set(), "kimi-k3.1-pro", "max", 10),
    "thinker": (None, set(), "glm-5.3", "high", 10),
    "researcher": ({"read", "grep", "find", "bash"}, {"mcp"}, "glm-5.3", "high", 100),
    "executer": ({"read", "write", "edit", "bash", "grep", "find"}, KIMCHI_WEB | {"mcp"}, "glm-5.3", "high", 150),
    "partitioner": ({"read", "write", "bash", "grep", "find"}, KIMCHI_WEB | {"mcp"}, "glm-5.3-flash", "high", 80),
    "bug-hunter": ({"read", "write", "grep"}, KIMCHI_WEB | {"mcp"}, "deepseek-v4.1-flash-1214", "high", 60),
    "simple-tasks": ({"read", "bash", "grep", "find"}, KIMCHI_WEB | {"mcp"}, "deepseek-v4.1-flash-1214", "low", 100),
}
KIMCHI_SERENA = {"researcher", "partitioner", "simple-tasks"}  # agents the Serena fragment applies to
# Text that is only true on Claude Code.
CLAUDE_ONLY = re.compile(r"\.claude\b|/delegate-kit:|mcp__\w+__|\b(?:Glob|WebSearch|WebFetch)\b"
                         r"|`(?:Read|Write|Edit|Bash|Grep|Skill)`|\b(?:Read|Write|Edit|Bash|Grep) tool\b")


def compose_kimchi(*args):
    r = run_py(ROOT / "bin" / "compose.py", "--host", "kimchi", *args)
    if r.returncode != 0:
        failures.append("compose.py --host kimchi %s exited %d:\n%s" % (" ".join(map(str, args)), r.returncode, r.stderr.strip()))
    return r


def check_kimchi_agents(folder, enable):
    found = {p.stem: p for p in Path(folder).glob("*.md")}
    if set(found) != set(KIMCHI_AGENTS):
        failures.append("kimchi roster is %s, expected %s" % (sorted(found), sorted(KIMCHI_AGENTS)))
    for name, path in sorted(found.items()):
        if name not in KIMCHI_AGENTS:
            continue
        tools, blocked, model, thinking, turns = KIMCHI_AGENTS[name]
        # The allowlist that keeps every other MCP server out; the generic `mcp` tool stays blocked.
        allowed = [] if blocked & KIMCHI_WEB or tools is None else sorted(KIMCHI_WEB)
        if "serena" in enable and name in KIMCHI_SERENA:
            allowed += ["mcp__serena", "serena"]
        text = path.read_text(encoding="utf-8")
        head = text.split("---", 2)[1].strip().splitlines()
        fm = dict((k, v.strip()) for k, _, v in (line.partition(":") for line in head))
        want = {"models": '["kimchi-dev/%s"]' % model, "thinking": thinking, "max_turns": str(turns),
                "skills": "false"}
        if tools is None:
            want.update(tools="none", extensions="false")
        else:
            for key, names in (("tools", tools), ("disallowed_tools", blocked),
                               ("extensions", set(allowed or ["delegate-kit"]))):
                got = fm.get(key, "").split(", ") if fm.get(key) else []
                if set(got) != names or len(got) != len(names):
                    failures.append("kimchi %s (--enable %r): %s is %s, expected %s" % (name, enable, key, got, sorted(names)))
            want.update({k: fm.get(k) for k in ("tools", "disallowed_tools", "extensions") if k in fm})  # judged just above
        got = {k: v for k, v in fm.items() if k != "description"}
        if got != want or not fm.get("description"):
            failures.append("kimchi %s (--enable %r): frontmatter %s, expected %s plus a description" % (name, enable, got, want))
        for m in CLAUDE_ONLY.finditer(text):
            failures.append("kimchi %s (--enable %r) still says %r" % (name, enable, m.group(0)))


def check_kimchi_assets(home):
    """The skills, prompts, extensions, card and director launcher, as installed."""
    text = {}
    for rel in ("skills/subagents/SKILL.md", "skills/subagents/partition.md", "skills/focus/SKILL.md",
                "prompts/delegate-kit-run.md", "prompts/delegate-kit-focus.md", "delegate-kit/bin/card.md",
                "delegate-kit/director.md", "delegate-kit/bin/director",
                "extensions/delegate-kit-guard.js", "extensions/delegate-kit-session.js"):
        path = home / rel
        if not path.is_file():
            failures.append("kimchi install did not write %s" % rel)
            return
        text[rel] = path.read_text(encoding="utf-8")
        for m in re.finditer(CLAUDE_ONLY.pattern + r"|claude --agent|<!-- delegate-kit:|maxTurns", text[rel]):
            if rel.endswith(".md"):
                failures.append("kimchi %s still says %r" % (rel, m.group(0)))
        left = re.search(r"__[A-Z_]+__", text[rel])
        if left:
            failures.append("kimchi %s still holds the placeholder %s" % (rel, left.group(0)))
    for name, (_, _, model, thinking, _) in KIMCHI_AGENTS.items():
        if "| %s | `kimchi-dev/%s` | %s |" % (name, model, thinking) not in text["skills/subagents/SKILL.md"]:
            failures.append("the kimchi skill's table does not give %s its model" % name)
    if "$ARGUMENTS" not in text["prompts/delegate-kit-run.md"]:
        failures.append("the kimchi run prompt does not take the objective")
    m = re.search(r"^const PYTHON = (.+);\nconst HOOK = (.+);$", text["extensions/delegate-kit-session.js"], re.M)
    if not m:
        failures.append("the kimchi session extension was not given its paths")
        return
    with tempfile.TemporaryDirectory() as proj:  # exactly as the extension runs it
        r = subprocess.run([json.loads(m.group(1)), "-I", "-S", json.loads(m.group(2))], capture_output=True, text=True,
                           input=json.dumps({"event": "start", "source": "startup", "session_id": "s", "cwd": proj}))
    if r.returncode != 0 or "delegate-kit" not in r.stdout:
        failures.append("installed kimchi_hook did not give the session card: rc %d, %r" % (r.returncode, r.stdout + r.stderr))
    m = re.search(r"^const PYTHON = (.+);\nconst SCAN = (.+);$", text["extensions/delegate-kit-guard.js"], re.M)
    if not m:
        failures.append("the kimchi guard extension was not given its paths")
        return
    for command, denied in (("git push", True), ("git status", False)):  # exactly as the extension runs it
        r = subprocess.run([json.loads(m.group(1)), "-I", "-S", json.loads(m.group(2))],
                           input=json.dumps({"command": command}), capture_output=True, text=True)
        if r.returncode != 0 or bool(r.stdout) != denied:
            failures.append("installed git_scan on %r: rc %d, output %r" % (command, r.returncode, r.stdout + r.stderr))


def check_kimchi_backup():
    """Files the user already had survive every later install, and our own are not backed up."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        backup = home / "delegate-kit" / "backup"
        for rel in ("agents/thinker.md", "skills/subagents/SKILL.md", "skills/subagents/extra.md"):
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text("mine\n", encoding="utf-8")

        def state():
            return {p.relative_to(home).as_posix(): p.read_bytes() for p in home.rglob("*") if p.is_file()}

        before = state()
        compose_kimchi("--home", home, "--enable", "", "--dry-run")
        if state() != before:
            failures.append("compose --host kimchi --dry-run changed files")
        compose_kimchi("--home", home, "--enable", "")
        compose_kimchi("--home", home, "--enable", "serena")
        want = ["agents/thinker.md.1", "skills/subagents.1/SKILL.md", "skills/subagents.1/extra.md"]
        got = sorted(p.relative_to(backup).as_posix() for p in backup.rglob("*") if p.is_file())
        if got != want or any((backup / rel).read_text(encoding="utf-8") != "mine\n" for rel in got):
            failures.append("kimchi backup holds %s, expected the user's files %s" % (got, want))
        if (home / "skills/subagents/extra.md").exists():
            failures.append("kimchi install left the old skill's files beside the new one")
        (home / "agents/thinker.md").write_text("edited\n", encoding="utf-8")
        compose_kimchi("--home", home, "--enable", "")
        second = backup / "agents/thinker.md.2"
        if not second.is_file() or second.read_text(encoding="utf-8") != "edited\n":
            failures.append("a hand-edited kimchi agent was not backed up separately")


def check_kimchi_install():
    """`--host kimchi --home` installs a launcher whose scripts use their own kit dir."""
    with tempfile.TemporaryDirectory() as tmp:
        home, other = Path(tmp).resolve() / "with space", Path(tmp).resolve() / "claude"
        if compose_kimchi("--home", home, "--enable", "").returncode != 0:
            return
        kit = home / "delegate-kit"
        check_kimchi_assets(home)
        want = {"dk", "director", "card.md"} | {n + ".py" for n in (
            "kitdir", "git_scan", "kimchi_hook", "card", "meter", "focus", "partition", "bench", "squash", "events")}
        got = {p.name for p in (kit / "bin").iterdir()}
        if got != want or not (kit / "config.json").is_file():
            failures.append("kimchi install has %s in bin/, expected %s and a config.json" % (sorted(got), sorted(want)))
        set_focus_auto = compose_kimchi("--home", home, "--enable", "", "--focus-auto", "open")
        if set_focus_auto.returncode == 0 and \
                json.loads((kit / "config.json").read_text(encoding="utf-8")).get("focus", {}).get("auto") != "open":
            failures.append("compose --host kimchi --focus-auto open did not set focus.auto")
        sh = shutil.which("sh")
        if not sh:
            skipped.append("`sh` not on PATH: the Kimchi dk launcher did not run")
            return
        # The path agents are told to use works as written, and CLAUDE_CONFIG_DIR does not redirect it.
        m = re.search(r"`(sh [^`]*/bin/dk) partition", (home / "agents" / "executer.md").read_text(encoding="utf-8"))
        if not m:
            failures.append("the kimchi executer does not name the dk launcher")
            return
        for folder, value in ((kit, 11111), (other / "delegate-kit", 22222)):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "calibration.json").write_text(json.dumps({"overhead": value, "hop_tokens": 1000}), encoding="utf-8")
        proj = Path(tmp) / "proj"
        proj.mkdir()
        (proj / "a.py").write_text("x = 1\n", encoding="utf-8")
        (proj / "wus.json").write_text('[{"id": "W1", "kind": "apply", "seeds": {"paths": ["a.py"]}}]', encoding="utf-8")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(other))
        r = subprocess.run([sh, "-c", m.group(1) + " partition auto --wu wus.json --out-dir out"],
                           cwd=proj, env=env, capture_output=True, text=True)
        try:
            overhead = json.loads((proj / "out" / "partition.json").read_text(encoding="utf-8"))["params"]["overhead"]
        except (OSError, ValueError, KeyError):
            overhead = None
        if r.returncode != 0 or overhead != 11111:
            failures.append("kimchi `dk partition auto` (rc %d) used overhead %r, expected its own calibration.json's 11111: %s"
                            % (r.returncode, overhead, (r.stdout + r.stderr).strip()[:300]))


def check_kimchi_mcp_detection():
    with tempfile.TemporaryDirectory() as home:
        for servers, want in (({"__kimchi-studio-connector__serena": {"url": "x"}}, True),
                              ({"serena": {"disabled": True}}, False), ({"serenade": {}}, False)):
            (Path(home) / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
            env = dict(os.environ, HOME=home, USERPROFILE=home)
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "compose.py"), "--host", "kimchi", "--home", home, "--list"],
                               capture_output=True, text=True, env=env)
            try:
                got = {f["name"]: f["mcp_present"] for f in json.loads(r.stdout)["fragments"]}["serena"]
            except (ValueError, KeyError):
                got = None
            if got is not want:
                failures.append("compose --host kimchi --list with servers %s: serena present = %r, expected %r %s"
                                % (list(servers), got, want, r.stderr.strip()[:200]))


def check_kimchi_bench():
    """`bench` on synthetic Kimchi transcripts: subagents beside their parent, a compaction, a fork that
    copies history, and a failed request."""
    def asst(eid, tokens_in, out, *calls, **usage):
        return {"type": "message", "id": eid, "timestamp": "2026-03-02T10:00:0%s.000Z" % eid[-1],
                "message": {"role": "assistant", "model": "glm-x", "stopReason": "stop",
                            "usage": dict({"input": tokens_in, "output": out, "cacheRead": 0, "cacheWrite": 0}, **usage),
                            "content": [{"type": "toolCall", "id": "same", "name": n, "arguments": a} for n, a in calls]
                            or ([{"type": "text", "text": "ok"}] if out else [])}}

    def head(sid, **extra):
        return dict({"type": "session", "version": 3, "id": sid, "timestamp": "2026-03-02T10:00:00.000Z", "cwd": "/p"}, **extra)
    record = {"type": "custom", "customType": "subagents:record", "id": "r1", "timestamp": "2026-03-02T10:00:02.000Z",
              "data": {"type": "executer", "description": "[W1] x", "sessionId": "KID", "parentSessionId": "TOP"}}
    history = [asst("a1", 1000, 50, ("Agent", {}), ("bash", {"command": "ls"}), cacheRead=500), record, record,
               {"type": "compaction", "id": "c1", "timestamp": "2026-03-02T10:00:03.000Z"},
               asst("a4", 300, 20, ("read", {"path": "a.py"})), asst("a5", 0, 0)]
    files = {"1_TOP": [head("TOP")] + history,
             "2_KID": [head("KID", parentSession="/elsewhere/1_TOP.jsonl"),
                       {"type": "custom", "customType": "kimchi:subagent-session", "data": {"type": "executer"}},
                       asst("b1", 700, 10, ("edit", {"path": "a.py"}))],
             "3_FORK": [head("FORK", parentSession="/elsewhere/1_TOP.jsonl")] + history + [asst("f9", 400, 5)]}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "sessions" / "proj"
        folder.mkdir(parents=True)
        for name, recs in files.items():
            (folder / (name + ".jsonl")).write_text("\n".join(map(json.dumps, recs)) + "\n", encoding="utf-8")

        def bench(*args):
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "bench.py"), "--host", "kimchi", "--json", *args],
                               capture_output=True, text=True, env=dict(os.environ, KIMCHI_CODING_AGENT_DIR=tmp), timeout=60)
            if r.returncode != 0:
                failures.append("bench --host kimchi %s exited %d: %s" % (" ".join(args), r.returncode, r.stderr.strip()[-300:]))
            return json.loads(r.stdout) if r.returncode == 0 else None
        one = bench("TOP", "--price", "glm-x=1,1,1,1")
        if one is not None:
            rows = one["agents"]
            got = [(a["type"], a["requests"], a["tool_calls"], a["peak_context"]) for a in rows]
            if got != [("main", 2, 3, 1500), ("executer", 1, 1, 700)] or rows[1]["description"] != "[W1] x":
                failures.append("bench on a kimchi session gave %s" % got)
        both = bench("--summary", "--since", "2026-03-01")
        if both is not None:
            got = (both["main"]["requests"], both["main"]["tool_calls"], both["by_type"].get("executer", {}).get("runs"),
                   both["duplicates_removed"]["requests"])
            if got != (3, 3, 1, 2):
                failures.append("bench --summary on kimchi sessions gave %s, expected (3, 3, 1, 2)" % (got,))


def check_kimchi_live_session(probe, kimchi, kit, env):
    """The session extension and the director launcher in the installed Kimchi."""
    def run(scripts, prompt="SCRIPT:MAIN", program=kimchi, extra=None, **kw):
        seen, _, stderr, _ = probe.run_kimchi(program, scripts, lambda folder: None, prompt=prompt,
                                              env=dict(env, **(extra or {})), **kw)
        return seen, stderr

    def said(seen, script):
        """Everything one session was told: the last request holds the whole history."""
        item = ([i for i in seen if i["script"] == script] or [{"user": "", "results": []}])[-1]
        return item["user"] + " ".join(item["results"])

    def expect(label, text, *wanted):
        for w in wanted:
            if w not in text:
                failures.append("--live %s: %r not seen in: %s" % (label, w, text[-500:]))

    plan = '# FOCUS\n## Done when\n- `true` passes\n## Plan\n- [>] 1. do it\n- [ ] LAST. Check every "Done when" line\n' \
           "## Now\nrun it\n## Parked\n## Failures\n## Ask\n"
    seen, stderr = run({"F": [("write", {"path": ".delegate-kit/focus.md", "content": plan})]
                        + [probe.bash("echo %d" % i) for i in range(18)]}, "/delegate-kit-focus fix SCRIPT:F now")
    expect("focus", said(seen, "F") + stderr, "[FOCUS]", "commands since you updated", "FOCUS: command not run", "FOCUS: not finished")
    seen, _ = run({"MAIN": [probe.agent("executer", "SUB", model="mock/call"), probe.bash("echo x")],
                   "SUB": [probe.bash("echo one"), probe.bash("echo two")]}, tokens={"MAIN": 160000, "SUB": 155000})
    expect("main meter", said(seen, "MAIN"), "160k")
    expect("executer meter", said(seen, "SUB"), "SIZE-HANDBACK")
    if not shutil.which("sh"):
        return
    with tempfile.TemporaryDirectory() as tmp:
        os.symlink(kimchi, os.path.join(tmp, "kimchi"))
        seen, _ = run({"MAIN": [probe.agent("simple-tasks", "SUB", model="mock/call")], "SUB": [probe.bash("echo s")]},
                      program=["sh", str(kit / "bin" / "director")], extra={"PATH": tmp + os.pathsep + os.environ["PATH"]})
    tools = {i["script"]: set(i["tools"]) for i in seen}
    if "Agent" not in tools.get("MAIN", ()) or tools["MAIN"] & {"bash", "read", "write", "edit"} or "bash" not in tools.get("SUB", ()):
        failures.append("--live director: it should only direct, and its agents keep their tools: %s" % tools)


def check_kimchi_live():
    """Spawn every composed agent in the installed Kimchi and compare the tools the model was offered."""
    sys.path.insert(0, str(ROOT / "research"))
    import kimchi_probe as probe
    kimchi = probe.find_kimchi()
    if not kimchi:
        failures.append("--live: kimchi is not installed (not on PATH)")
        return
    ids = {name: "A%d" % i for i, name in enumerate(KIMCHI_AGENTS)}
    scripts = {i: [] for i in ids.values()}
    scripts[ids["executer"]] = [probe.bash("echo DKBLOCKME")]
    scripts["MAIN"] = [probe.agent(name, i, model="mock/call") for name, i in ids.items()]
    seen, _, stderr, _ = probe.run_kimchi(
        kimchi, scripts, lambda folder: compose_kimchi("--out", folder, "--enable", ""))
    first = {}
    for item in seen:
        first.setdefault(item["script"], item)
    for name, i in ids.items():
        tools, blocked, _, thinking, _ = KIMCHI_AGENTS[name]
        if i not in first:
            failures.append("--live: kimchi never ran %s %s" % (name, stderr.strip()[-300:]))
            continue
        got = set(first[i]["tools"])
        want = set() if tools is None else tools | (KIMCHI_WEB - blocked)
        if got != want:
            failures.append("--live: %s was given %s, expected %s" % (name, sorted(got), sorted(want)))
        if first[i]["model"] != "call" or first[i]["effort"] != thinking:
            failures.append("--live: %s ran model %r with thinking %r, expected the call's model and %r"
                            % (name, first[i]["model"], first[i]["effort"], thinking))
    last = [item for item in seen if item["script"] == ids["executer"]][-1:]
    if not last or "dk-probe-blocked" not in " ".join(last[0]["results"]):
        failures.append("--live: an extension could not block the executer's bash, so a git guard would not work")
    check_kimchi_live_install(probe, kimchi)
    print("live: kimchi %s spawned %d of %d composed agents" % (probe.kimchi_version(kimchi), len(set(first) & set(ids.values())), len(ids)))


def check_kimchi_live_install(probe, kimchi):
    """Install to the default path under an empty HOME and run Kimchi there. It has no login, so it can't
    reach a real model. The folder is no git repository, so a push that gets through fails harmlessly."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve() / "home"
        home.mkdir()
        env = dict(HOME=str(home), USERPROFILE=str(home), KIMCHI_CODING_AGENT_DIR="", KIMCHI_API_KEY="")
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "compose.py"), "--host", "kimchi"],
                           capture_output=True, text=True, env=dict(os.environ, **env))
        if r.returncode != 0:
            failures.append("--live: compose to the default kimchi folder exited %d: %s" % (r.returncode, r.stderr.strip()))
            return
        push = probe.bash("git push")
        scripts = {"MAIN": [push, probe.agent("executer", "SUB", model="mock/call")], "SUB": [push, probe.bash("echo fine")],
                   "FORK": [probe.bash("echo pad")] * 2 + [push], "RUN": []}  # the fork already holds MAIN's two calls

        def run(label, want, prompt="SCRIPT:MAIN", args=()):
            """`want`: script -> whether the guard must block its push."""
            seen, _, stderr, _ = probe.run_kimchi(kimchi, scripts, lambda folder: None, prompt=prompt, args=args, env=env)
            for script, blocked in want.items():
                results = " ".join(([item for item in seen if item["script"] == script] or [{"results": ["<never ran>"]}])[-1]["results"])
                if ("git_guard:" in results) != blocked or ("not a git repository" in results) == blocked:
                    failures.append("--live %s: the push in %s should %s: %s" % (label, script, "be blocked" if blocked else "run", results[:300]))
            return seen, stderr

        # The allow rule compose suggests lets an agent run `dk partition`, and nothing else.
        rule = re.search(r'^  ("bash\(.*")$', r.stdout, re.M)
        if not rule:
            failures.append("--live: compose did not print the permission rule for dk partition")
            return
        rules = home / ".config/kimchi/harness/permissions.json"
        rules.write_text('{"allow": ["write", %s]}' % rule.group(1), encoding="utf-8")
        dk = "sh ~/.config/kimchi/harness/delegate-kit/bin/dk "
        wus = '[{"id": "W1", "kind": "apply", "seeds": {"paths": ["a.py"]}}]'
        seen = probe.run_kimchi(kimchi, {
            "MAIN": [probe.agent("partitioner", "DK", model="mock/call")],
            "DK": [("write", {"path": "wus.json", "content": wus}),
                   probe.bash("cd . && " + dk + "partition auto --wu wus.json --out-dir out"), probe.bash("sh ./other.sh")],
        }, lambda folder: None, env=dict(env, KIMCHI_PERMISSIONS="auto"))[0]
        rules.unlink()
        got = ([item["results"] for item in seen if item["script"] == "DK"] or [[]])[-1]
        if len(got) != 3 or "1 WUs -> 1 clusters" not in got[1] or "Blocked" not in got[2]:
            failures.append("--live: with the suggested rule, dk partition should run and other scripts should not: %s" % got)

        saved = Path(tmp) / "sessions"
        seen, _ = run("saved session", {"MAIN": False, "SUB": True}, args=("--session-dir", str(saved)))
        if not seen or "delegate-kit subagent fleet" not in seen[0]["system"]:
            failures.append("--live: the subagents skill is not offered to the main session")
        if not seen or "delegate-kit" not in seen[0]["user"]:
            failures.append("--live: the first prompt did not carry the session card")
        run("unsaved session", {"MAIN": False, "SUB": True}, args=("--no-session",))
        mains = [p for p in saved.rglob("*.jsonl") if "kimchi:subagent-session" not in p.read_text(encoding="utf-8").split("\n")[1]]
        if len(mains) != 1:
            failures.append("--live: expected one main session file, found %d" % len(mains))
        else:  # a fork's header names a parent session, like a subagent's, but it is the user's own
            bench = home / ".config/kimchi/harness/delegate-kit/bin/bench.py"
            r = run_py(bench, "--json", str(mains[0]))
            got = [(a["type"], a["requests"], a["tool_calls"]) for a in json.loads(r.stdout)["agents"]] if r.returncode == 0 else r.stderr
            if got != [("main", 3, 2), ("executer", 3, 2)]:
                failures.append("--live: bench on the saved session gave %s" % (got,))
            run("forked session", {"FORK": False}, "SCRIPT:FORK", ("--fork", str(mains[0]), "--session-dir", str(saved / "fork")))
        seen, _ = run("run prompt", {}, "/delegate-kit-run fix SCRIPT:RUN now")
        if not seen or "as the director" not in seen[0]["user"] or "> fix SCRIPT:RUN now" not in seen[0]["user"]:
            failures.append("--live: /delegate-kit-run did not expand")
        kit = home / ".config/kimchi/harness/delegate-kit"
        check_kimchi_live_session(probe, kimchi, kit, env)
        (kit / "bin/git_scan.py").unlink()
        (kit / "bin/kimchi_hook.py").unlink()
        _, stderr = run("broken guard", {"SUB": False})
        if "the git guard could not run" not in stderr:
            failures.append("--live: a broken guard gave no warning: %s" % stderr.strip()[-300:])
        if "size meter and focus tracking could not run" not in stderr:
            failures.append("--live: a broken session hook gave no warning: %s" % stderr.strip()[-300:])


def check_kimchi(live):
    for enable in ("", all_integrations()):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for out in (a, b):
                compose_kimchi("--out", out, "--enable", enable)
            for pa in sorted(Path(a).glob("*.md")):
                pb = Path(b) / pa.name
                if not pb.is_file() or pa.read_bytes() != pb.read_bytes():
                    failures.append("kimchi %s is not byte-identical across two composes" % pa.name)
            check_kimchi_agents(a, enable)
            if run_py(ROOT / "bin" / "compose.py", "--host", "kimchi", "--out", a, "--director-model", "opus").returncode == 0:
                failures.append("compose --host kimchi accepted --director-model, which does nothing there")
    check_kimchi_install()
    check_kimchi_backup()
    check_kimchi_mcp_detection()
    check_kimchi_bench()
    r = run_py(ROOT / "hooks" / "kimchi_hook.py", "--selftest")
    if r.returncode != 0:
        failures.append("kimchi_hook.py --selftest failed:\n%s" % (r.stdout + r.stderr).strip())
    if live:
        check_kimchi_live()


def check_claude():
    enable = all_integrations()
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        first = compose_into(a, enable)
        second = compose_into(b, enable)

        if [p.name for p in first] != [p.name for p in second]:
            failures.append("compose produced a different set of files on two runs")
        else:
            for pa, pb in zip(first, second):
                if pa.read_bytes() != pb.read_bytes():
                    failures.append(
                        "%s is not byte-identical across two composes — the cache "
                        "prefix would change on every spawn" % pa.name
                    )

        check_roster(first)

        for path in first:
            head = path.read_text(encoding="utf-8").split("---", 2)
            fm = head[1] if len(head) > 2 else ""
            m = re.search(r"^tools:(.*)$", fm, re.M)
            if not m:
                failures.append(
                    "%s has no `tools:` line, so it inherits every built-in tool "
                    "(~29k tokens of schema per spawn)" % path.name
                )
                continue
            value = m.group(1).strip()
            if value in ("", "[]", '""', "''", "none", "None"):
                failures.append(
                    "%s declares `tools: %s`, which grants every MCP tool in the "
                    "environment rather than none" % (path.name, value or "<empty>")
                )

        starved = {"director": ["Agent", "Task"], "thinker": ["Skill"],
                   "super-thinker": ["Skill"]}
        for path in first:
            if path.stem not in starved:
                continue
            head = path.read_text(encoding="utf-8").split("---", 2)
            if len(head) <= 2:
                failures.append("%s has no parseable frontmatter" % path.name)
                continue
            m = re.search(r"^tools:(.*)$", head[1], re.M)
            got = [t.strip() for t in (m.group(1) if m else "").split(",") if t.strip()]
            if sorted(got) != sorted(starved[path.stem]):
                failures.append(
                    "%s composed with tools %r, expected %r -- a fragment has "
                    "widened an agent whose value is what it cannot do"
                    % (path.stem, got, starved[path.stem])
                )

    for tpl in sorted(TEMPLATES.glob("*.md")):
        hit = VOLATILE.search(tpl.read_text(encoding="utf-8"))
        if hit:
            failures.append(
                "%s contains %r, which would vary between composes and break the "
                "cache prefix" % (tpl.name, hit.group(0))
            )

    check_serena_fragment()
    check_director_model()
    check_focus_auto()
    check_install()
    check_scripts_and_guard()
    check_bench_summary()
    check_card_and_main_hooks()
    check_events()


def main():
    ap = argparse.ArgumentParser(description="Regression checks for the composed agents and the scripts.")
    ap.add_argument("--host", choices=("all", "claude", "kimchi"), default="all")
    ap.add_argument("--live", action="store_true", help="also spawn the Kimchi agents in the installed Kimchi (fake model)")
    ap.add_argument("--allow-skip", action="store_true", help="pass even when a check could not run here")
    args = ap.parse_args()
    if args.live and args.host == "claude":
        ap.error("--live is a Kimchi check")
    if args.host != "kimchi":
        check_claude()
    if args.host != "claude":
        check_kimchi(args.live)

    if failures:
        print("FAIL (%d)" % len(failures))
        for f in failures:
            print("  - " + f)
        return 1
    if skipped:
        for note in skipped:
            print("SKIPPED: " + note)
        if not args.allow_skip:
            print("FAIL: %d check(s) could not run; install `sh` (Git Bash) or pass --allow-skip" % len(skipped))
            return 1
        print("WARNING: passing with skipped checks (--allow-skip); this is NOT a full pass")
    if args.host == "kimchi":
        print("ok: kimchi agents match the table and are deterministic; launchers, guard scanner, session hook, skills, prompts and backups work; MCP detection and bench work")
        return 0
    print("ok: composition is deterministic; every agent has a real tools: grant; "
          "partition tooling installs and runs; git guard wired; card and main-meter hooks wired; director model selectable and sticky; focus wired (Stop gate, launcher, --focus-auto sticky)"
          + ("; kimchi agents match the table" if args.host == "all" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
