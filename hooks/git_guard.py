#!/usr/bin/env python3
"""PreToolUse hook (matcher: Bash|PowerShell) - deny destructive git commands and all pushes to subagents.

Reads the hook JSON on stdin. Acts only when the input carries an `agent_id`
(i.e. the call comes from a subagent); the user's own session is never touched.
On a match it prints a permissionDecision=deny JSON and exits 0. Anything else
(any other command, parse error, crash) prints nothing and exits 0: pass-through,
no decision, so the normal permission flow applies. This hook never grants permission.

This file is the Claude Code side; git_scan.py judges the command line and is shared with other hosts.
It is a guardrail against habitual commands, not a sandbox: `python -c "subprocess..."` bypasses it.

Main-session context meter: when the call has no `agent_id` and nothing was denied, this hook also
asks meter.py (same directory) for a main-agent nudge and, if there is one, emits it as a PreToolUse
pass-through `additionalContext` (no permission decision). The guard decision is computed and
serialized FIRST; the meter runs inside try/except and can never change a deny or raise. Set
`meter.main.enabled: false` in ~/.claude/delegate-kit/config.json to turn it off.
Focus (focus.py, imported only when <project>/.delegate-kit/focus.json exists) is consulted after the guard
verdict: a focus tick may deny (T-DENY reason) or add context to the same additionalContext as the meter.

    python git_guard.py --selftest      # exits non-zero on any mismatch
"""
import base64
import json
import os
import sys


def _load_py(modname, filename):
    """Import a sibling .py from this file's directory by path.

    Compiling costs ~10 ms per call, so bytecode is cached under <config>/delegate-kit/pyc
    (sys.pycache_prefix, even when PYTHONDONTWRITEBYTECODE is set) instead of beside the plugin files.
    """
    import importlib.util

    old = (sys.pycache_prefix, sys.dont_write_bytecode)
    try:
        sys.dont_write_bytecode = True  # kitdir says where the cache is, so it can't be cached there itself
        import kitdir

        sys.pycache_prefix = os.path.join(kitdir.kit_dir(), "pyc")
        sys.dont_write_bytecode = False
        spec = importlib.util.spec_from_file_location(
            modname, os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.pycache_prefix, sys.dont_write_bytecode = old


_scan = _load_py("delegate_kit_git_scan", "git_scan.py")
check_command, PUSH_MESSAGE = _scan.check_command, _scan.PUSH_MESSAGE


def evaluate(payload):
    """Hook payload dict -> deny reason or None."""
    if not isinstance(payload, dict) or not payload.get("agent_id"):
        return None  # main session (or unknown): never interfere
    tool = payload.get("tool_name")
    if tool not in (None, "Bash", "PowerShell"):
        return None
    tin = payload.get("tool_input")
    cmd = tin.get("command") if isinstance(tin, dict) else None
    if not isinstance(cmd, str):
        return None
    return check_command(cmd, ps=(tool == "PowerShell"))


# ---------------------------------------------------------------- selftest

def _enc(script):
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _ps(cmd, tool="PowerShell", **kw):
    d = {"tool_name": tool, "tool_input": {"command": cmd}}
    d.update(kw)
    return d


PAYLOADS = [
    # (payload, expect_deny)
    ({"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "git -C . stash"}}, True),
    ({"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "git add a.py"}}, False),
    ({"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "git push origin main"}}, True),
    ({"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}, False),  # main session
    ({"tool_name": "Bash", "tool_input": {"command": "git stash"}}, False),  # main session
    ({"agent_id": "", "tool_name": "Bash", "tool_input": {"command": "git stash"}}, False),
    ({"agent_id": "a1", "tool_name": "Read", "tool_input": {"command": "git stash"}}, False),
    ({"agent_id": "a1", "tool_name": "Bash", "tool_input": {}}, False),
    ({"agent_id": "a1", "tool_name": "Bash", "tool_input": None}, False),
    ([], False),
    # PowerShell tool: same guard, PowerShell lexing
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git push origin main"}}, True),
    ({"tool_name": "PowerShell", "tool_input": {"command": "git push origin main"}}, False),  # main session
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git status; git push"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git status && git stash"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git status | Select-Object -First 3"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "& git push"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "& \"C:\\Program Files\\Git\\bin\\git.exe\" push"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "C:\\Git\\bin\\git.exe stash"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git `push origin main"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git reset --hard HEAD~1"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Write-Host \"$(git push)\""}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Write-Host $(git push)"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "iex \"git push\""}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Invoke-Expression 'git stash'"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "powershell -Command \"git push\""}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "bash -c 'git push'"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git add -A"}}, True),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git add src\\a.py"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git add .\\src\\a.py"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Get-ChildItem C:\\Git\\bin"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Select-String \"git push\" docs\\x.md"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git commit -m \"fix git push docs\""}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git commit -m \"say `\"git push`\"\""}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "git commit -m @'\ngit push is banned\ngit stash too\n'@"}}, False),
    ({"agent_id": "a1", "tool_name": "PowerShell", "tool_input": {"command": "Write-Host 'git push'"}}, False),
    ({"agent_id": "a1", "tool_name": "Write", "tool_input": {"command": "git push"}}, False),
    # PowerShell -EncodedCommand (base64 UTF-16LE): decoded and rescanned; undecodable is denied
    (_ps("powershell -EncodedCommand " + _enc("git push origin main"), agent_id="a1"), True),
    (_ps("pwsh -enc " + _enc("git stash"), agent_id="a1"), True),
    (_ps("powershell.exe -NoProfile -ec " + _enc("git push"), agent_id="a1"), True),
    (_ps("powershell -e " + _enc("git reset --hard"), agent_id="a1"), True),
    (_ps("POWERSHELL -ENCODEDC " + _enc("& git push"), agent_id="a1"), True),
    (_ps("powershell -enc " + _enc("Write-Host $(git push)"), agent_id="a1"), True),
    (_ps("powershell -enc " + _enc("powershell -Command 'git push'"), agent_id="a1"), True),
    (_ps("powershell -enc " + _enc("git push"), tool="Bash", agent_id="a1"), True),
    (_ps("powershell -enc " + _enc("git push").rstrip("="), agent_id="a1"), True),  # missing padding
    (_ps("powershell -enc !!notbase64!!", agent_id="a1"), True),
    (_ps("powershell -enc QQ==", agent_id="a1"), True),  # decodes to one byte: not UTF-16LE
    (_ps("powershell -enc " + base64.b64encode(b"\xff\xfe\xfe\xdc").decode(), agent_id="a1"), True),  # lone surrogate
    (_ps("powershell -enc " + _enc("git status"), agent_id="a1"), False),
    (_ps("powershell -NoProfile -EncodedCommand " + _enc("Get-ChildItem; git log -5"), agent_id="a1"), False),
    (_ps("powershell -enc " + _enc("Write-Host 'git push'"), agent_id="a1"), False),
    (_ps("powershell -enc", agent_id="a1"), False),  # no value: nothing to run
    (_ps("powershell -ExecutionPolicy Bypass -File x.ps1", agent_id="a1"), False),
    (_ps("powershell -enc " + _enc("git push")), False),  # main session
    (_ps("powershell -enc !!notbase64!!"), False),  # main session
]


def selftest():
    bad = 0
    total = 0
    bad += _scan.selftest()
    for payload, want in PAYLOADS:
        total += 1
        got = evaluate(payload) is not None
        if got != want:
            bad += 1
            print("FAIL (payload, expected %s): %r" % ("deny" if want else "pass-through", payload))
    n, b = selftest_meter()
    total += n
    bad += b
    n, b = selftest_focus()
    total += n
    bad += b
    print("git_guard selftest: %d cases, %d failed" % (total, bad))
    return 1 if bad else 0


def _old_deny_bytes(reason):
    """The deny line exactly as this hook wrote it before the meter existed (independent of deny_output)."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}}) + "\n"


def selftest_meter():
    """Deny output is byte-identical whatever the meter does; subagents never reach the meter."""
    global meter_nudge, _load_meter
    real, real_loader, calls, bad, total = meter_nudge, _load_meter, [], 0, 0
    main_ls = {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "ls"}}

    def boom(payload):
        calls.append(payload)
        raise RuntimeError("meter exploded")

    def says(payload):
        calls.append(payload)
        return "delegate-kit context meter: test"

    def silent(payload):
        calls.append(payload)
        return None

    def bad_loader():
        raise ImportError("no meter")

    def expect(ok, what):
        nonlocal bad, total
        total += 1
        if not ok:
            bad += 1
            print("FAIL (meter): " + what)

    try:
        # 1. every deny case: output == the pre-meter bytes whatever the meter would say or do
        denied = [(p, evaluate(p)) for p, want in PAYLOADS if want]
        denied += [({"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": c}}, check_command(c))
                   for c in _scan.DENY]
        for impl in (real, silent, says, boom):
            meter_nudge = impl
            for payload, reason in denied:
                expect(bool(reason) and handle(json.dumps(payload)) == _old_deny_bytes(reason),
                       "deny bytes changed for %r" % (payload,))
        _load_meter = bad_loader  # the real wrapper's own try/except, with the import failing
        meter_nudge = real
        for payload, reason in denied[:5]:
            expect(handle(json.dumps(payload)) == _old_deny_bytes(reason), "deny changed when meter import fails")
        expect(handle(json.dumps(main_ls)) == "", "pass-through changed when meter import fails")
        _load_meter = real_loader
        # 2. a raising meter leaves a main pass-through unchanged
        meter_nudge = boom
        expect(handle(json.dumps(main_ls)) == "", "raising meter must leave pass-through unchanged")
        # 3. subagent payloads never call the meter
        calls.clear()
        meter_nudge = says
        for payload in (
            {"agent_id": "a1", "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "git status"}},
            {"agent_id": "a1", "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "git push"}},
            {"agent_id": "a1", "tool_name": "Read", "tool_input": {}},
        ):
            expect(handle(json.dumps(payload)) in ("", _old_deny_bytes(PUSH_MESSAGE)),
                   "unexpected subagent output: %r" % (payload,))
        expect(not calls, "meter was called for a subagent payload")
        # 4. a main-session pass-through carries the nudge as PreToolUse additionalContext, no decision
        got = handle(json.dumps(dict(main_ls, tool_input={"command": "git push"})))
        out = json.loads(got)["hookSpecificOutput"] if got else {}
        expect(out == {"hookEventName": "PreToolUse", "additionalContext": "delegate-kit context meter: test"}
               and got.endswith("\n"), "main nudge output shape: %r" % got)
        expect(len(calls) == 1, "meter should be called once for a main pass-through")
        # 5. silent meter and junk input give no output
        meter_nudge = silent
        expect(handle(json.dumps(main_ls)) == "", "silent meter: empty output")
        expect(handle("not json") == "" and handle("") == "" and handle("[]") == "", "junk input: empty output")
        # 6. the real meter, end to end: kill switch off => nothing; a 250k-context transcript => nudge
        meter_nudge = real
        expect(_real_meter_roundtrip(), "real meter round trip through handle()")
    finally:
        meter_nudge, _load_meter = real, real_loader
    return total, bad


def selftest_focus():
    """Focus wiring: no focus.json -> focus never imported; a stale tracker denies; a git deny still wins."""
    global _load_focus, meter_nudge
    import tempfile

    real_loader, real_meter, bad, total = _load_focus, meter_nudge, 0, 0
    here = os.path.dirname(os.path.abspath(__file__))
    if not os.path.isfile(os.path.join(here, "focus.py")):
        return 0, 0

    def expect(ok, what):
        nonlocal bad, total
        total += 1
        if not ok:
            bad += 1
            print("FAIL (focus): " + what)

    def pl(proj, cmd, sid="fs"):
        return {"session_id": sid, "cwd": proj, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                "tool_input": {"command": cmd}}

    keep = {k: os.environ.get(k) for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(tmp, "cfg")
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
            proj = os.path.join(tmp, "proj")
            os.makedirs(proj)
            meter_nudge = lambda payload: None  # noqa: E731

            def no_import():
                raise AssertionError("focus imported without focus.json")

            _load_focus = no_import
            expect(handle(json.dumps(pl(proj, "ls"))) == "", "no focus.json: nothing, focus not imported")
            _load_focus = real_loader
            focus = real_loader()
            focus.on_prompt({"session_id": "fs", "cwd": proj, "hook_event_name": "UserPromptSubmit",
                             "prompt": "/delegate-kit:focus do the thing"})
            with open(os.path.join(proj, ".delegate-kit", "focus.md"), "w", encoding="utf-8") as fh:
                fh.write("# FOCUS\n## Done when\n- `ok` passes\n## Plan\n- [>] 1. do a\n"
                         '- [ ] LAST. Check every "Done when" line; evidence = proof for each\n'
                         "## Now\ndo a\n## Parked\n## Failures\n## Ask\n")
            outs = [handle(json.dumps(pl(proj, "ls %d" % i))) for i in range(20)]
            ctxs = [json.loads(o)["hookSpecificOutput"] for o in outs if o]
            deny = [c for c in ctxs if c.get("permissionDecision") == "deny"]
            expect(any("FOCUS" in c.get("additionalContext", "") for c in ctxs), "focus context reaches the model")
            expect(bool(deny) and deny[0]["hookEventName"] == "PreToolUse"
                   and deny[0]["permissionDecisionReason"].startswith("FOCUS: command not run."),
                   "stale tracker: focus deny with its reason")
            expect(handle(json.dumps(dict(pl(proj, "git push"), agent_id="a1"))) == _old_deny_bytes(PUSH_MESSAGE),
                   "git deny wins over focus")
            expect(handle(json.dumps(dict(pl(proj, "ls"), agent_id="a1"))) == "", "subagent: no focus")
            _load_focus = lambda: (_ for _ in ()).throw(ImportError("boom"))  # noqa: E731
            expect(handle(json.dumps(pl(proj, "ls"))) == "", "focus import failure: pass-through")
    finally:
        _load_focus, meter_nudge = real_loader, real_meter
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return total, bad


def _real_meter_roundtrip():
    import tempfile

    if not os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "meter.py")):
        return True
    old = os.environ.get("CLAUDE_CONFIG_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(tmp, "cfg")
        try:
            tp = os.path.join(tmp, "t.jsonl")
            with open(tp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "assistant", "message": {
                    "id": "m1", "model": "x", "usage": {"input_tokens": 10, "cache_read_input_tokens": 250000}}}) + "\n")
            payload = {"session_id": "rt", "transcript_path": tp, "hook_event_name": "PreToolUse",
                       "tool_name": "Bash", "tool_input": {"command": "ls"}}
            first = handle(json.dumps(payload))
            ctx = (json.loads(first).get("hookSpecificOutput") or {}).get("additionalContext", "") if first else ""
            again = handle(json.dumps(payload))  # once per crossing
            os.makedirs(os.path.join(tmp, "cfg", "delegate-kit"), exist_ok=True)
            with open(os.path.join(tmp, "cfg", "delegate-kit", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"meter": {"main": {"enabled": False}}}, fh)
            payload["session_id"] = "rt2"
            off = handle(json.dumps(payload))
            return "context meter" in ctx and again == "" and off == ""
        finally:
            if old is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = old


# -------------------------------------------------------------------- main

def deny_output(reason):
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    ) + "\n"


def nudge_output(text):
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    ) + "\n"


def _load_meter():
    """Import meter.py (lazy: only a main-session pass-through gets here)."""
    return _load_py("delegate_kit_meter", "meter.py")


def _load_focus():
    """Import focus.py (lazy: only when <project>/.delegate-kit/focus.json exists)."""
    return _load_py("delegate_kit_focus", "focus.py")


def meter_nudge(payload):
    """Main-agent nudge text for this payload, or None. Never raises."""
    try:
        return _load_meter().main_nudge(payload)
    except Exception:
        return None


def focus_tick(payload):
    """-> {"context": str} | {"deny": str} | None. One stat on the fast path (no focus.json: nothing is
    imported). Never raises."""
    try:
        proj = os.environ.get("CLAUDE_PROJECT_DIR", "").strip() or (payload.get("cwd") or "")
        if not proj or not os.path.isfile(os.path.join(proj, ".delegate-kit", "focus.json")):
            return None
        r = _load_focus().on_tick(payload, "pre")
        return r if isinstance(r, dict) else None
    except Exception:
        return None


def handle(raw):
    """Hook stdin text -> stdout text ('' = no decision). The git deny is decided and serialized first;
    then a focus deny (which skips the meter, so no crossed meter level is spent on an undelivered nudge);
    then focus context + meter nudge as one additionalContext."""
    try:
        payload = json.loads(raw) if raw.strip() else None
        reason = evaluate(payload)
        if reason:
            return deny_output(reason)
    except Exception:
        return ""  # on error: no decision (pass-through)
    if not isinstance(payload, dict) or payload.get("agent_id"):
        return ""  # subagent (or unknown): neither focus nor the meter is consulted
    try:
        f = focus_tick(payload)
        if f and isinstance(f.get("deny"), str) and f["deny"]:
            return deny_output(f["deny"])
        ftext = f.get("context") if f else None
        text = meter_nudge(payload)
        parts = [t for t in (ftext, text) if isinstance(t, str) and t]
        return nudge_output("\n\n".join(parts)) if parts else ""
    except Exception:
        return ""


def main():
    if "--selftest" in sys.argv[1:]:
        try:
            return selftest()
        except Exception:
            import traceback

            traceback.print_exc()
            print("git_guard selftest: crashed")
            return 1  # a crashing selftest must not look green
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        out = handle(raw)
    except Exception:
        return 0
    if out:
        sys.stdout.write(out)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
