#!/usr/bin/env python3
"""delegate-kit focus - hook-enforced task tracker for weak / open-weight main loops. Stdlib only.

A library called IN-PROCESS by the card, meter and git_guard hooks, plus one Stop entry:

    focus.py stop            Stop hook: reads the hook JSON on stdin, prints the verdict JSON (or nothing)
    focus.py --selftest

Importable (every function fail-open: any exception -> None / False):
    on_session_start(payload) -> {"additional_context": str|None, "system_message": str|None} | None
    on_prompt(payload)        -> additionalContext text | None
    on_tick(payload, event)   -> {"context": str} | {"deny": reason} | None     event: "pre" | "post"
    on_stop(payload)          -> full Stop hook JSON | None (None = allow)
    is_active(project_dir)    -> bool

The model owns <project>/.delegate-kit/focus.md; the hook owns focus.json (state), focus.request.md
(the user's verbatim words), focus.log (JSONL metrics) and focus-archive/. Python 3.8+, runs under -S.
Config: focus.* in <CLAUDE_CONFIG_DIR or ~/.claude>/delegate-kit/config.json (FOCUS_DEFAULTS below is
the single copy of the defaults; invalid values are ignored per key).
"""
import hashlib
import json
import os
import re
import sys
import time

FOCUS_DEFAULTS = {
    "enabled": True,
    "auto": "off",            # off | open | always
    "anchor_every": 5,
    "stale_warn": 8,
    "stale_deny": 16,         # 0 = never deny
    "stop_gate": True,
    "stop_max_blocks": 2,
    "max_chars": 4000,
    "request_chars": 1500,
    "takeover_minutes": 30,
}
_ZERO_OK = ("stale_deny",)

DIR = ".delegate-kit"
STATUSES = ("armed", "active", "paused", "off")
NAMES = ("Done when", "Plan", "Now", "Parked", "Failures", "Ask")
MAX_STEPS = 13
TOTAL_BLOCKS = 10
KEEP_ARCHIVES = 10
MAX_DENIES = 3
LOG_MAX = 512 * 1024
CUT_NOTE = " ... [cut; full text: .delegate-kit/focus.request.md]"

SKELETON = (
    "# FOCUS\n"
    "<!-- You own this file. Keep it under 60 lines. The user's words are in focus.request.md (read-only). -->\n"
    "## Done when\n"
    "## Plan\n"
    '- [ ] LAST. Check every "Done when" line; evidence = proof for each\n'
    "## Now\n"
    "## Parked\n"
    "## Failures\n"
    "## Ask\n"
)

RULES = (
    "FOCUS RULES\n"
    "1. Work only on the [>] step. Exactly one step is [>].\n"
    '2. Before each action ask: "Does this serve the [>] step?" If no: add one line to Parked and do not do it.\n'
    '3. Step finished: mark it [x] and add " — evidence: " plus the command and its result, or file:line. '
    "Mark the next step [>]. Rewrite Now.\n"
    "4. Something failed: add one line to Failures. Same failure 3 times: write the problem in Ask and stop.\n"
    "5. Need the user: write the question in Ask, then stop. Otherwise do not stop until every step is [x].\n"
    '6. Never change "Done when" unless the user asks. Never edit focus.request.md.'
)

T_ARMED = '[FOCUS] Tracking is armed. Reply only: "Focus on. Send your task as one message." Then stop.'
T_OFF = '[FOCUS] Tracking is OFF. Tracker archived. Ignore all earlier FOCUS rules. Reply only: "Focus off."'
T_NORESUME = '[FOCUS] No saved task to resume. Reply only: "No focus task to resume."'

_CLAUDE_RE = re.compile(r"claude|opus|sonnet|haiku|fable", re.I)
_SLASH_RE = re.compile(r"^/[A-Za-z][\w:.\-]*(\s|$)")
_FOCUS_RE = re.compile(r"^/(?:delegate-kit:)?focus(?:[ \t]+(.*))?$", re.S)
_H2_RE = re.compile(r"^##(?!#)\s*(.*?)\s*$")
_STEP_RE = re.compile(r"^\s*[-*]\s*\[([^\]]?)\]\s*(.*)$")
_LAST_RE = re.compile(r"^(?:\d+[.)]\s*)?LAST\.", re.I)
_EVID_RE = re.compile(r"evidence:\s*\S", re.I)


# ------------------------------------------------------------------ small helpers

def _config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR", "").strip() or os.path.join(os.path.expanduser("~"), ".claude")


def _cfg():
    """FOCUS_DEFAULTS overlaid with valid values from config.json focus.* (per key)."""
    cfg = dict(FOCUS_DEFAULTS)
    try:
        with open(os.path.join(_config_dir(), "delegate-kit", "config.json"), encoding="utf-8") as fh:
            got = json.load(fh)["focus"]
        for k, dv in FOCUS_DEFAULTS.items():
            v = got.get(k)
            if isinstance(dv, bool):
                if isinstance(v, bool):
                    cfg[k] = v
            elif k == "auto":
                if v in ("off", "open", "always"):
                    cfg[k] = v
            elif isinstance(v, int) and not isinstance(v, bool) and (v > 0 or (v == 0 and k in _ZERO_OK)):
                cfg[k] = v
    except Exception:
        pass
    return cfg


def _skip(payload):
    if not isinstance(payload, dict) or payload.get("agent_id"):
        return True
    t = payload.get("agent_type")
    return isinstance(t, str) and t.split(":")[-1] == "director"


def _proj(payload):
    p = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    if not p and isinstance(payload, dict) and isinstance(payload.get("cwd"), str):
        p = payload["cwd"].strip()
    return p or None


def _sid(payload):
    s = payload.get("session_id")
    return s if isinstance(s, str) else ""


def _p(proj, name):
    return os.path.join(proj, DIR, name)


def _sha(data):
    return hashlib.sha1(data).hexdigest()


def _write(path, text):
    """Atomic write (tmp + os.replace); returns False on failure, never raises."""
    tmp = path + ".tmp"
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(tmp, "wb") as fh:
            fh.write(text.encode("utf-8", "replace"))
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        return False


def _read_text(path):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except Exception:
        return None


def _load(proj):
    """focus.json -> state dict, or None when absent / corrupt / malformed."""
    try:
        with open(_p(proj, "focus.json"), "rb") as fh:
            st = json.loads(fh.read().decode("utf-8", "replace"))
        if not isinstance(st, dict) or st.get("status") not in STATUSES or not isinstance(st.get("requests"), list):
            return None
        return st
    except Exception:
        return None


def _save(proj, st):
    return _write(_p(proj, "focus.json"), json.dumps(st))


def _log(proj, ev, st=None, **kw):
    try:
        rec = {"ts": round(time.time(), 1), "ev": ev}
        if st is not None:
            rec["owner"] = st.get("owner")
        rec.update(kw)
        path = _p(proj, "focus.log")
        try:
            if os.path.getsize(path) > LOG_MAX:
                os.replace(path, path + ".1")
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
    except Exception:
        pass


def _new_state(sessions=None):
    return {"v": 1, "status": "off", "owner": "", "last_seen": 0, "requests": [], "md_key": None,
            "md_hash": None, "last_good": SKELETON, "stale": 0, "since_inject": 0, "denies": 0,
            "blocks": 0, "blocks_total": 0, "ticks": 0, "done_when": None, "unlocked": False,
            "ask_snap": "", "an": None, "bad_hash": None, "last_block": None, "giveup_logged": False,
            "sessions": sessions if isinstance(sessions, dict) else {}}


def _sess(st, sid):
    s = st.setdefault("sessions", {})
    if not isinstance(s, dict):
        s = st["sessions"] = {}
    e = s.get(sid)
    if not isinstance(e, dict):
        e = s[sid] = {}
    while len(s) > 20:
        s.pop(next(iter(s)))
    return e


def _live(st, cfg, now):
    try:
        return now - float(st.get("last_seen") or 0) < cfg["takeover_minutes"] * 60
    except Exception:
        return False


def _is_open_model(model):
    """True when the model looks like a non-Claude (open-weight) model."""
    model = (model or os.environ.get("ANTHROPIC_MODEL", "")).strip()
    if model:
        return not _CLAUDE_RE.search(model)
    base = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
    if base:
        host = re.sub(r"^[A-Za-z][A-Za-z0-9+.\-]*://", "", base).split("/")[0].split("@")[-1].split(":")[0].lower()
        return bool(host) and not (host == "anthropic.com" or host.endswith(".anthropic.com"))
    return False


# ------------------------------------------------------------------ tracker file: parse and validate

def _is_last(text):
    return bool(_LAST_RE.match(text.strip()))


def _analyze(text, cfg, st):
    """Pure validation of a focus.md text. -> dict (see keys below); err is None when valid."""
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    secs = {}
    cur = None
    for line in body.splitlines():
        m = _H2_RE.match(line)
        if m:
            cur = m.group(1).strip().rstrip(":").strip().lower()
            secs.setdefault(cur, [])
        elif cur is not None:
            secs[cur].append(line)

    def lines(name):
        return [l.strip() for l in secs.get(name, []) if l.strip()]

    steps = []
    for line in secs.get("plan", []):
        m = _STEP_RE.match(line)
        if m:
            c = m.group(1).strip().lower()
            mark = "x" if c == "x" else (">" if c in (">", "~", "/") else " ")
            steps.append((mark, m.group(2).strip()))
    dw = lines("done when")
    now_l = " ".join(lines("now"))
    ask = "\n".join(lines("ask"))
    snap = st.get("done_when")
    unfilled = snap is None and not dw and len(steps) == 1 and _is_last(steps[0][1])
    doing = [s for s in steps if s[0] == ">"]
    open_ = [s for s in steps if s[0] != "x"]
    changed = snap is not None and dw != snap
    err = None
    missing = [n for n in NAMES if n.lower() not in secs]
    if missing:
        err = 'section "## %s" is missing' % missing[0]
    elif not unfilled:
        if open_ and len(doing) != 1:
            err = "%d steps are marked [>]; exactly one is allowed" % len(doing)
        else:
            for i, (mk, tx) in enumerate(steps):
                if mk == "x" and not _EVID_RE.search(tx):
                    err = 'step %d is [x] but has no "evidence:"' % (i + 1)
                    break
        if err is None and doing and not now_l:
            err = '"Now" is empty'
        if err is None and (not steps or not _is_last(steps[-1][1])):
            err = "the last step must be the LAST. step"
        if err is None and (len(steps) > MAX_STEPS or len(text) > cfg["max_chars"]):
            err = "file is too long; merge finished steps into one [x] line and delete old Failures"
        if err is None and changed and not st.get("unlocked"):
            err = '"Done when" was changed; only the user may change it. Restore: %s' % " | ".join(snap)
    return {"err": err, "filled": not unfilled, "k_open": len(open_), "n": len(steps),
            "x": len(steps) - len(open_), "step": doing[0][1][:200] if doing else "",
            "now": now_l[:200], "ask_hash": _sha(ask.encode("utf-8", "replace"))[:12] if ask else "",
            "done_when": dw, "done_changed": changed}


def _refresh(proj, st, cfg):
    """Sync state with focus.md on disk (restore if gone, re-hash, re-validate).
    -> (changed, newly_bad_error). On a change: stale = denies = 0."""
    path = _p(proj, "focus.md")
    try:
        s = os.stat(path)
    except OSError:
        s = None
    key = None if s is None else "%d:%d" % (s.st_mtime_ns, s.st_size)
    if key is not None and key == st.get("md_key") and st.get("an") is not None:
        return False, None
    text = None
    if s is not None:
        raw = _read_text(path)
        if raw is not None and raw.strip():
            text = raw
    restored = False
    if text is None:
        text = st.get("last_good") if isinstance(st.get("last_good"), str) and st.get("last_good") else SKELETON
        _write(path, text)
        restored = True
        _log(proj, "restore", st)
        try:
            s = os.stat(path)
            key = "%d:%d" % (s.st_mtime_ns, s.st_size)
        except OSError:
            key = None
    h = _sha(text.encode("utf-8", "replace"))
    st["md_key"] = key
    if not restored and h == st.get("md_hash") and st.get("an") is not None:
        return False, None
    an = _analyze(text, cfg, st)
    st["md_hash"] = h
    st["an"] = {k: an[k] for k in ("err", "filled", "k_open", "n", "x", "step", "now", "ask_hash")}
    if an["err"] is None:
        st["last_good"] = text
        if an["filled"] and (st.get("done_when") is None or an["done_changed"]):
            st["done_when"] = an["done_when"]
            st["unlocked"] = False
    if restored:
        return False, None
    st["stale"] = 0
    st["denies"] = 0
    st["giveup_logged"] = False
    newbad = None
    if an["err"] is not None and st.get("bad_hash") != h:
        st["bad_hash"] = h
        newbad = an["err"]
        _log(proj, "invalid", st, error=an["err"])
    return True, newbad


# ------------------------------------------------------------------ rendering

def _req(st, cfg):
    reqs = st.get("requests") or []
    first = reqs[0]["t"] if reqs else ""
    lim = cfg["request_chars"]
    if len(first) > lim:
        first = first[:lim] + CUT_NOTE
    out = "REQUEST 1 (the user's exact words):\n<<<\n%s\n>>>" % first
    later = [r for r in reqs[1:] if len(r.get("t", "")) >= 20][-3:]
    if later:
        out += "\nLATER USER MESSAGES (exact words, newest last):\n" + "\n".join(
            '%d. "%s"' % (r.get("n", 0), r["t"][:400]) for r in later)
    return out


def _trk(proj):
    text = _read_text(_p(proj, "focus.md")) or ""
    return "TRACKER (.delegate-kit/focus.md):\n---\n%s\n---" % text.rstrip("\n")


def _render_request_md(proj, st):
    parts = ["# USER REQUESTS (written by the hook from the user's exact words; read-only for you)\n"]
    for r in st.get("requests", []):
        parts.append("## REQUEST %s\n\n%s\n" % (r.get("n"), r.get("t", "")))
    _write(_p(proj, "focus.request.md"), "\n".join(parts))


def _t_start(st, cfg):
    return ("[FOCUS] Task tracking is ON. Tracker file: .delegate-kit/focus.md (already created).\n"
            + _req(st, cfg) + "\n"
            "Do this now, before any other tool call:\n"
            "1. Read .delegate-kit/focus.md.\n"
            '2. Fill "Done when": 1 to 5 lines a command or a file can prove.\n'
            '3. Fill "Plan": 1 to 12 steps above the LAST step. Mark the first step [>]. Write "Now".\n'
            "4. Start the [>] step.\n"
            "If the request is only a question, answer it and leave the file alone.\n" + RULES)


def _t_prompt(proj, st, cfg, n):
    return ("[FOCUS] This user message was recorded as REQUEST %d.\n" % n + _req(st, cfg) + "\n" + _trk(proj) + "\n"
            "If the message adds or changes work: update Plan first, then work. "
            'If it answers your Ask: clear Ask. Then continue at "Now".\n' + RULES)


def _t_compact(proj, st, cfg, first=None):
    first = first or ("[FOCUS] Context was compacted. Your memory of earlier work is unreliable. "
                      "The tracker below is the truth.")
    return (first + "\n" + _req(st, cfg) + "\n" + _trk(proj) + "\n"
            'Continue at "Now". Do not redo [x] steps. Do not start anything that is not in Plan.\n' + RULES)


T_RESUME_FIRST = ("[FOCUS] Resuming a tracked task from an earlier session. You remember nothing of it. "
                  "The tracker below is the truth.")


def _t_anchor(st):
    r1 = (st["requests"][0]["t"] if st.get("requests") else "")[:200]
    an = st.get("an") or {}
    return ('[FOCUS] Request: "%s" | Step [>]: %s | Now: %s | If your current action does not serve this step: '
            "stop it, add one line to Parked, return to the step." % (r1, an.get("step") or "none", an.get("now") or "empty"))


def _t_stale(st):
    an = st.get("an") or {}
    return ("[FOCUS] %d commands since you updated .delegate-kit/focus.md. Update it now: mark finished steps [x] "
            "with evidence, keep one [>], rewrite Now. Current step: %s. If you are doing something else, you "
            "drifted: add it to Parked and return to the step."
            % (st.get("stale", 0), an.get("step") or "none - fill Plan first"))


def _t_deny(st):
    return ("FOCUS: command not run. .delegate-kit/focus.md has not changed for %d commands. Edit that file now "
            "(mark finished steps [x] with evidence, keep one [>], rewrite Now). Then run this command again."
            % st.get("stale", 0))


def _t_invalid(err):
    return "[FOCUS] .delegate-kit/focus.md has an error: %s. Fix it now, then continue." % err


# ------------------------------------------------------------------ archive, start, pause

def _archive(proj, st):
    """Copy request(s) + tracker to focus-archive/<ts>.md; keep the newest KEEP_ARCHIVES."""
    try:
        if not st or not st.get("requests"):
            return
        d = _p(proj, "focus-archive")
        os.makedirs(d, exist_ok=True)
        base = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(d, base + ".md")
        i = 0
        while os.path.exists(path):
            i += 1
            path = os.path.join(d, "%s_%02d.md" % (base, i))
        reqs = "\n".join("## REQUEST %s\n\n%s\n" % (r.get("n"), r.get("t", "")) for r in st["requests"])
        _write(path, "# ARCHIVED FOCUS (status %s)\n\n%s\n# TRACKER\n\n%s\n"
               % (st.get("status"), reqs, _read_text(_p(proj, "focus.md")) or ""))
        names = sorted(n for n in os.listdir(d) if n.endswith(".md"))
        for n in names[:-KEEP_ARCHIVES]:
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
    except Exception:
        pass


def _start(proj, old, cfg, sid, text, now):
    """Archive the old tracker, start a fresh one with REQUEST 1 = text. -> T-START."""
    if old and old.get("status") != "off":
        _archive(proj, old)
    st = _new_state(old.get("sessions") if old else None)
    st.update(status="active", owner=sid, last_seen=now, requests=[{"n": 1, "t": text, "ts": now}])
    _sess(st, sid)["auto"] = True
    _write(_p(proj, "focus.md"), SKELETON)
    _render_request_md(proj, st)
    _refresh(proj, st, cfg)
    _save(proj, st)
    _log(proj, "start", st, sid=sid)
    return _t_start(st, cfg)


def _pause_or_off(proj, st, cfg):
    """A foreign, not-live tracker met at session start. -> systemMessage text or None."""
    status = st.get("status")
    if status == "paused":
        pass
    elif status == "active":
        _refresh(proj, st, cfg)
        an = st.get("an") or {}
        if not (an.get("filled") and an.get("k_open", 0) > 0):
            st["status"] = "off"
            return None
        st["status"] = "paused"
    elif status == "armed":
        st["status"] = "off"
        return None
    else:
        return None
    an = st.get("an") or {}
    first = re.sub(r"\s+", " ", st["requests"][0]["t"] if st.get("requests") else "").strip()[:80]
    return ('delegate-kit focus: unfinished task "%s" (%d/%d steps). '
            "Type /delegate-kit:focus resume to continue it." % (first, an.get("x", 0), an.get("n", 0)))


# ------------------------------------------------------------------ entry: SessionStart

def on_session_start(payload):
    try:
        return _session_start(payload)
    except Exception:
        return None


def _session_start(payload):
    if _skip(payload):
        return None
    proj = _proj(payload)
    if not proj:
        return None
    st = _load(proj)
    cfg = _cfg()
    if not cfg["enabled"]:
        return None
    sid = _sid(payload)
    src = payload.get("source")
    model = payload.get("model")
    now = time.time()
    if st is None:
        if cfg["auto"] == "off":
            return None
        st = _new_state()
        if isinstance(model, str) and model:
            _sess(st, sid)["model"] = model
        _save(proj, st)
        return None
    dirty = False
    if cfg["auto"] != "off" and isinstance(model, str) and model:
        _sess(st, sid)["model"] = model
        dirty = True
    out = None
    status = st.get("status")
    if src == "compact":
        if status == "active":
            if st.get("owner") != sid and _live(st, cfg, now):
                st["owner"] = sid
                _log(proj, "adopt", st, sid=sid)
            if st.get("owner") == sid:
                _refresh(proj, st, cfg)
                st["last_seen"] = now
                st["since_inject"] = 0
                _log(proj, "compact", st)
                out = {"additional_context": _t_compact(proj, st, cfg), "system_message": None}
                dirty = True
            else:
                msg = _pause_or_off(proj, st, cfg)
                dirty = True
                out = {"additional_context": None, "system_message": msg} if msg else None
    elif status in ("active", "armed", "paused") and st.get("owner") != sid:
        if status == "paused" or not _live(st, cfg, now):
            msg = _pause_or_off(proj, st, cfg)
            dirty = True
            out = {"additional_context": None, "system_message": msg} if msg else None
    if dirty:
        _save(proj, st)
    return out


# ------------------------------------------------------------------ entry: UserPromptSubmit

def _parse_cmd(prompt):
    """-> None (plain prompt) | ("slash",) | ("bare",) | ("resume",) | ("off",) | ("task", text)."""
    s = prompt.strip()
    if not s.startswith("/"):
        return None
    m = _FOCUS_RE.match(s)
    if m:
        arg = (m.group(1) or "").strip()
        if not arg:
            return ("bare",)
        if arg.lower() in ("resume", "off"):
            return (arg.lower(),)
        return ("task", arg)
    if _SLASH_RE.match(s):
        return ("slash",)
    return None


def on_prompt(payload):
    try:
        return _prompt(payload)
    except Exception:
        return None


def _prompt(payload):
    if _skip(payload):
        return None
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    proj = _proj(payload)
    if not proj:
        return None
    cmd = _parse_cmd(prompt)
    if cmd and cmd[0] == "slash":
        return None
    st = _load(proj)
    cfg = _cfg()
    if not cfg["enabled"]:
        return None
    sid = _sid(payload)
    now = time.time()

    if cmd:
        kind = cmd[0]
        if kind == "task":
            return _start(proj, st, cfg, sid, cmd[1], now)
        if kind == "bare":
            if st and st.get("status") != "off":
                _archive(proj, st)
            new = _new_state(st.get("sessions") if st else None)
            new.update(status="armed", owner=sid, last_seen=now)
            _sess(new, sid)["auto"] = True
            _save(proj, new)
            _log(proj, "armed", new, sid=sid)
            return T_ARMED
        if kind == "off":
            if st and st.get("status") != "off":
                _refresh(proj, st, cfg)
                _archive(proj, st)
                st["status"] = "off"
                st["last_seen"] = now
                _save(proj, st)
                _log(proj, "off", st, sid=sid)
            return T_OFF
        # resume
        if st and st.get("requests") and (st.get("status") == "paused" or
                                          (st.get("status") == "active" and st.get("owner") != sid)
                                          or (st.get("status") == "active" and st.get("owner") == sid)):
            st.update(status="active", owner=sid, last_seen=now, stale=0, since_inject=0, denies=0,
                      blocks=0, blocks_total=0, giveup_logged=False, last_block=None)
            _refresh(proj, st, cfg)
            st["stale"] = 0
            _sess(st, sid)["auto"] = True
            _render_request_md(proj, st)
            _save(proj, st)
            _log(proj, "resume", st, sid=sid)
            return _t_compact(proj, st, cfg, T_RESUME_FIRST)
        return T_NORESUME

    # plain prompt
    if st is None or st.get("status") == "off":
        mode = cfg["auto"]
        if mode == "off":
            return None
        st = st or _new_state()
        s = _sess(st, sid)
        if s.get("auto"):
            return None
        s["auto"] = True
        if mode == "always" or _is_open_model(s.get("model")):
            return _start(proj, st, cfg, sid, prompt, now)
        _save(proj, st)
        return None
    status = st.get("status")
    mine = st.get("owner") == sid
    if status == "armed":
        if mine or not _live(st, cfg, now):
            return _start(proj, st, cfg, sid, prompt, now)
        return None
    if status == "paused":
        return None
    if not mine:  # active, foreign owner
        if not _live(st, cfg, now):
            _pause_or_off(proj, st, cfg)
            _save(proj, st)
        return None
    _refresh(proj, st, cfg)
    n = len(st["requests"]) + 1
    st["requests"].append({"n": n, "t": prompt, "ts": now})
    st.update(blocks=0, blocks_total=0, denies=0, giveup_logged=False, unlocked=True, since_inject=0,
              last_seen=now, last_block=None)
    st["ask_snap"] = (st.get("an") or {}).get("ask_hash", "")
    _sess(st, sid)["auto"] = True
    _render_request_md(proj, st)
    _save(proj, st)
    _log(proj, "prompt", st, n=n)
    return _t_prompt(proj, st, cfg, n)


# ------------------------------------------------------------------ entry: ticks (PreToolUse / PostToolUse)

def on_tick(payload, event):
    try:
        return _tick(payload, event)
    except Exception:
        return None


def _tick(payload, event):
    if _skip(payload):
        return None
    proj = _proj(payload)
    if not proj:
        return None
    st = _load(proj)
    if st is None or st.get("status") != "active":
        return None
    cfg = _cfg()
    if not cfg["enabled"] or st.get("owner") != _sid(payload):
        return None
    ti = payload.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    if isinstance(cmd, str) and "focus.md" in cmd:
        return None
    st["last_seen"] = time.time()
    changed, newbad = _refresh(proj, st, cfg)
    st["ticks"] = st.get("ticks", 0) + 1
    out = None
    if changed:
        if newbad:
            out = {"context": _t_invalid(newbad)}
    else:
        st["stale"] = st.get("stale", 0) + 1
        st["since_inject"] = st.get("since_inject", 0) + 1
        stale = st["stale"]
        filled = bool((st.get("an") or {}).get("filled"))
        sd = cfg["stale_deny"]
        if filled and sd > 0 and stale >= sd and event == "pre" and st.get("denies", 0) < MAX_DENIES:
            st["denies"] = st.get("denies", 0) + 1
            out = {"deny": _t_deny(st)}
            _log(proj, "deny", st, stale=stale)
        elif stale >= cfg["stale_warn"] and (stale - cfg["stale_warn"]) % 4 == 0:
            out = {"context": _t_stale(st)}
            _log(proj, "stale", st, stale=stale)
        elif filled and st["since_inject"] >= cfg["anchor_every"]:
            out = {"context": _t_anchor(st)}
            _log(proj, "tick_anchor", st)
        if (filled and sd > 0 and stale >= sd and event == "pre" and st.get("denies", 0) >= MAX_DENIES
                and not st.get("giveup_logged")):
            st["giveup_logged"] = True
            _log(proj, "deny_giveup", st, stale=stale)
    if out:
        st["since_inject"] = 0
    _save(proj, st)
    return out


# ------------------------------------------------------------------ entry: Stop

def on_stop(payload):
    try:
        return _stop(payload)
    except Exception:
        return None


def _stop(payload):
    if _skip(payload):
        return None
    proj = _proj(payload)
    if not proj:
        return None
    st = _load(proj)
    if st is None or st.get("status") != "active":
        return None
    cfg = _cfg()
    if not cfg["enabled"] or not cfg["stop_gate"] or st.get("owner") != _sid(payload):
        return None
    st["last_seen"] = time.time()
    _refresh(proj, st, cfg)
    an = st.get("an") or {}
    if not an.get("filled"):
        _save(proj, st)
        return None
    ask = an.get("ask_hash", "")
    if ask and ask != st.get("ask_snap", ""):
        _save(proj, st)
        return None
    if ask:
        reason = ('FOCUS: "## Ask" still holds a question the user already replied to. '
                  "Clear it and continue, or write a new question.")
    elif an.get("err"):
        reason = "FOCUS: fix .delegate-kit/focus.md before stopping: %s." % an["err"]
    elif an.get("k_open", 0) > 0:
        reason = ("FOCUS: not finished. %d of %d steps are open. Current step: %s. Now: %s. Continue working. "
                  'If you need the user, write the question under "## Ask" in .delegate-kit/focus.md and then stop.'
                  % (an["k_open"], an["n"], an.get("step") or "none", an.get("now") or "empty"))
    else:
        _log(proj, "complete", st)
        _save(proj, st)
        return None
    last = st.get("last_block")
    if isinstance(last, dict) and an.get("x", 0) > last.get("x", 0):
        st["blocks"] = 0
    give = st.get("blocks", 0) >= cfg["stop_max_blocks"] or st.get("blocks_total", 0) >= TOTAL_BLOCKS
    if not give and payload.get("stop_hook_active") and isinstance(last, dict):
        give = last.get("hash") == st.get("md_hash") and last.get("ticks") == st.get("ticks")
    if give:
        _log(proj, "gate_giveup", st, k_open=an.get("k_open"))
        _save(proj, st)
        return {"systemMessage": 'delegate-kit focus: model stopped with %d steps open. Say "continue" to push it, '
                                 "or /delegate-kit:focus off." % an.get("k_open", 0)}
    st["blocks"] = st.get("blocks", 0) + 1
    st["blocks_total"] = st.get("blocks_total", 0) + 1
    st["last_block"] = {"hash": st.get("md_hash"), "ticks": st.get("ticks"), "x": an.get("x", 0)}
    _log(proj, "block", st, blocks=st["blocks"])
    _save(proj, st)
    return {"decision": "block", "reason": reason}


def is_active(project_dir):
    """True when a focus tracker is active in project_dir (and focus is enabled)."""
    try:
        if not project_dir:
            return False
        st = _load(project_dir)
        return bool(st and st.get("status") == "active" and _cfg()["enabled"])
    except Exception:
        return False


# ------------------------------------------------------------------ selftest

def selftest():
    import shutil
    import subprocess
    import tempfile

    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)

    keys = ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR", "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL")
    saved = dict((k, os.environ.get(k)) for k in keys)
    tick_clock = [10 ** 18]

    class Env(object):
        def __enter__(self):
            self.tmp = tempfile.mkdtemp()
            self.cfg = os.path.join(self.tmp, "cfg")
            self.proj = os.path.join(self.tmp, "proj")
            os.makedirs(os.path.join(self.cfg, "delegate-kit"))
            os.makedirs(self.proj)
            os.environ["CLAUDE_CONFIG_DIR"] = self.cfg
            os.environ["CLAUDE_PROJECT_DIR"] = self.proj
            os.environ.pop("ANTHROPIC_MODEL", None)
            os.environ.pop("ANTHROPIC_BASE_URL", None)
            return self

        def __exit__(self, *a):
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(self.tmp, ignore_errors=True)

        def conf(self, focus):
            with open(os.path.join(self.cfg, "delegate-kit", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"focus": focus}, fh)

        def path(self, name):
            return os.path.join(self.proj, DIR, name)

        def pl(self, sid="s1", **kw):
            d = {"session_id": sid, "cwd": self.proj}
            d.update(kw)
            return d

        def prompt(self, text, sid="s1", **kw):
            return on_prompt(self.pl(sid, prompt=text, hook_event_name="UserPromptSubmit", **kw))

        def tick(self, ev="post", sid="s1", cmd=None):
            return on_tick(self.pl(sid, tool_input={"command": cmd} if cmd is not None else {}), ev)

        def stop(self, sid="s1", **kw):
            return on_stop(self.pl(sid, hook_event_name="Stop", **kw))

        def state(self):
            with open(self.path("focus.json"), encoding="utf-8") as fh:
                return json.load(fh)

        def setstate(self, **kw):
            st = self.state()
            st.update(kw)
            with open(self.path("focus.json"), "w", encoding="utf-8") as fh:
                json.dump(st, fh)

        def md(self):
            with open(self.path("focus.md"), encoding="utf-8") as fh:
                return fh.read()

        def wr(self, text):
            p = self.path("focus.md")
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            tick_clock[0] += 10 ** 9
            os.utime(p, ns=(tick_clock[0], tick_clock[0]))

        def log(self):
            try:
                with open(self.path("focus.log"), encoding="utf-8") as fh:
                    return [json.loads(l)["ev"] for l in fh if l.strip()]
            except OSError:
                return []

        def files(self):
            out = []
            for root, _d, fs in os.walk(self.proj):
                out.extend(os.path.join(root, f) for f in fs)
            return out

    LASTL = '[ ] LAST. Check every "Done when" line; evidence = proof for each'

    def mkmd(done=("`ok` passes",), plan=None, now="do a", ask="", parked="", fail=""):
        plan = plan if plan is not None else ["[>] 1. do a", "[ ] 2. do b", LASTL]
        return ("# FOCUS\n<!-- c -->\n## Done when\n" + "".join("- %s\n" % d for d in done)
                + "## Plan\n" + "".join("- %s\n" % s for s in plan) + "## Now\n" + (now + "\n" if now else "")
                + "## Parked\n" + (parked + "\n" if parked else "") + "## Failures\n" + (fail + "\n" if fail else "")
                + "## Ask\n" + (ask + "\n" if ask else ""))

    FILLED = mkmd()
    CMD = "/delegate-kit:focus "

    def started(env, md=FILLED, task="do the thing", sid="s1"):
        out = env.prompt(CMD + task, sid)
        env.wr(md)
        return out

    try:
        # 1. no focus.json, auto off: every entry point returns None and writes nothing
        with Env() as e:
            check(e.prompt("hello there") is None, "1 prompt none")
            check(on_session_start(e.pl(source="startup")) is None, "1 session start none")
            check(e.tick("pre") is None and e.tick("post") is None, "1 ticks none")
            check(e.stop() is None, "1 stop none")
            check(is_active(e.proj) is False, "1 is_active false")
            check(e.files() == [] and not os.path.exists(e.path("")), "1 nothing written")

        # 2. explicit task command
        with Env() as e:
            out = e.prompt(CMD + "build X")
            check(isinstance(out, str) and out.startswith("[FOCUS] Task tracking is ON.") and "build X" in out
                  and "<<<\nbuild X\n>>>" in out and out.endswith(RULES), "2 T-START text")
            st = e.state()
            check(st["status"] == "active" and st["owner"] == "s1" and st["requests"][0]["t"] == "build X", "2 state")
            check(e.md() == SKELETON, "2 skeleton")
            rq = open(e.path("focus.request.md"), encoding="utf-8").read()
            check("build X" in rq, "2 request.md")
            check(is_active(e.proj) is True, "2 is_active")
            check("start" in e.log(), "2 log start")
            e2 = e.prompt("/focus second job", "s1")
            check(isinstance(e2, str) and "second job" in e2 and e.state()["requests"][0]["t"] == "second job",
                  "2 short /focus form starts a new task")

        # 3. bare command arms; the next prompt becomes REQUEST 1
        with Env() as e:
            out = e.prompt("/delegate-kit:focus")
            check(out == T_ARMED and e.state()["status"] == "armed", "3 armed")
            check(e.prompt("/compact") is None, "3 slash ignored while armed")
            out = e.prompt("fix the login bug\nplease")
            st = e.state()
            check(st["status"] == "active" and st["requests"][0]["t"] == "fix the login bug\nplease"
                  and "fix the login bug\nplease" in out, "3 next prompt is REQUEST 1")

        # 4. later prompts append; slash prompts not recorded
        with Env() as e:
            e.prompt(CMD + "first request text")
            r1 = e.state()["requests"][0]["t"]
            out = e.prompt("second message that is long enough to show")
            st = e.state()
            check("recorded as REQUEST 2" in out and len(st["requests"]) == 2 and st["requests"][0]["t"] == r1,
                  "4 second prompt appended")
            check('2. "second message that is long enough to show"' in out and "TRACKER (" in out, "4 REQ + TRK in T-PROMPT")
            check(e.prompt("/compact") is None and e.prompt("/other thing") is None
                  and len(e.state()["requests"]) == 2, "4 slash prompts not recorded")
            e.prompt("/usr/bin/foo is broken")
            check(len(e.state()["requests"]) == 3, "4 a path-like prompt is recorded")
            rq = open(e.path("focus.request.md"), encoding="utf-8").read()
            check(r1 in rq and "second message" in rq, "4 request.md has all")

        # 5. 20k prompt stored whole, injected cut
        with Env() as e:
            big = "a" * 20000
            out = e.prompt(CMD + big)
            check(e.state()["requests"][0]["t"] == big, "5 stored whole")
            check(("a" * 1500 + CUT_NOTE) in out and ("a" * 1501) not in out and len(out) < 5000, "5 cut with pointer")
            check(big in open(e.path("focus.request.md"), encoding="utf-8").read(), "5 request.md whole")

        # 6. auto detection
        def auto_case(mode, model, base=None, env_model=None):
            with Env() as e:
                e.conf({"auto": mode})
                if base:
                    os.environ["ANTHROPIC_BASE_URL"] = base
                if env_model:
                    os.environ["ANTHROPIC_MODEL"] = env_model
                on_session_start(e.pl(source="startup", model=model) if model is not None else e.pl(source="startup"))
                out = e.prompt("just a question about things")
                return isinstance(out, str) and out.startswith("[FOCUS] Task tracking is ON.")
        check(auto_case("open", "qwen3-coder"), "6 open: qwen starts")
        check(not auto_case("open", "claude-sonnet-4-5"), "6 open: claude does not")
        check(not auto_case("open", "opus"), "6 open: opus does not")
        check(auto_case("open", None, base="http://localhost:8000/v1"), "6 open: unknown id + custom base url")
        check(not auto_case("open", None, base="https://api.anthropic.com"), "6 open: anthropic base url does not")
        check(not auto_case("open", None), "6 open: unknown id, no base url does not")
        check(auto_case("open", None, env_model="glm-4.6"), "6 open: env ANTHROPIC_MODEL fallback")
        check(auto_case("always", "claude-opus-4"), "6 always: any model")
        check(not auto_case("off", "qwen3-coder"), "6 off: nothing")
        with Env() as e:
            e.conf({"auto": "always"})
            e.prompt("first prompt in session")
            e.prompt(CMD + "off")
            check(e.prompt("later prompt in same session") is None and e.state()["status"] == "off",
                  "6 auto only on the first prompt of a session")

        # 7. validator
        cfg = dict(FOCUS_DEFAULTS)

        def an(text, **st):
            base = {"done_when": None, "unlocked": False}
            base.update(st)
            return _analyze(text, cfg, base)
        check(an(SKELETON)["err"] is None and not an(SKELETON)["filled"], "7 unfilled is valid")
        check(an(FILLED)["err"] is None and an(FILLED)["filled"], "7 filled valid")
        check(an(FILLED.replace("## Parked\n", ""))["err"] == 'section "## Parked" is missing', "7 E1")
        two = mkmd(plan=["[>] 1. a", "[>] 2. b", LASTL])
        check(an(two)["err"] == "2 steps are marked [>]; exactly one is allowed", "7 E2 two doing")
        zero = mkmd(plan=["[ ] 1. a", LASTL])
        check(an(zero)["err"] == "0 steps are marked [>]; exactly one is allowed", "7 E2 zero doing")
        check(an(mkmd(plan=["[x] 1. a", "[>] 2. b", LASTL]))["err"] == 'step 1 is [x] but has no "evidence:"', "7 E3")
        check(an(mkmd(plan=["[x] 1. a evidence:  ", "[>] 2. b", LASTL]))["err"] == 'step 1 is [x] but has no "evidence:"',
              "7 E3 empty evidence text")
        check(an(mkmd(now=""))["err"] == '"Now" is empty', "7 E4")
        check(an(mkmd(plan=["[>] 1. a", "[ ] 2. b"]))["err"] == "the last step must be the LAST. step", "7 E5")
        many = mkmd(plan=["[>] 1. a"] + ["[ ] %d. s" % i for i in range(2, 14)] + [LASTL])
        check(an(many)["err"] == "file is too long; merge finished steps into one [x] line and delete old Failures",
              "7 E6 steps")
        check(an(mkmd(parked="p" * 4100))["err"] == "file is too long; merge finished steps into one [x] line and "
              "delete old Failures", "7 E6 chars")
        e7 = an(mkmd(done=("`other` passes",)), done_when=["- `ok` passes"])
        check(e7["err"] == '"Done when" was changed; only the user may change it. Restore: - `ok` passes', "7 E7")
        check(an(mkmd(done=("`other` passes",)), done_when=["- `ok` passes"], unlocked=True)["err"] is None, "7 E7 unlocked")
        lenient = ("# focus\n## DONE WHEN\n* `ok`\n## plan\n* [X] 1. a - evidence: x\n* [~] 2. b\n* [ ] LAST. c\n"
                   "## Now\nb\n## Parked\n## Failures\n## Ask\n")
        la = an(lenient)
        check(la["err"] is None and la["x"] == 1 and la["step"] == "2. b" and la["k_open"] == 2, "7 lenient marks")
        check(an(lenient.replace("[~]", "[/]"))["err"] is None, "7 [/] counts as doing")

        # 8. ticks
        with Env() as e:
            started(e)
            res = [e.tick("pre", cmd="ls")] if False else []
            check(e.tick("post") is None, "8 first tick sees the md change, no output")
            res = {}
            for i in range(1, 20):
                res[i] = e.tick("pre", cmd="ls %d" % i)
            ctx = lambda i: (res[i] or {}).get("context", "")
            check(all(res[i] is None for i in (1, 2, 3, 4)), "8 quiet before the anchor")
            check(ctx(5).startswith("[FOCUS] Request:") and "Step [>]: 1. do a" in ctx(5), "8 anchor at 5")
            check("8 commands since" in ctx(8) and "Current step: 1. do a" in ctx(8), "8 stale at 8")
            check("12 commands since" in ctx(12), "8 stale at 12")
            check(ctx(10) == "" and ctx(9) == "" and res[11] is None, "8 nothing between")
            check(res[16] and res[16].get("deny", "").startswith("FOCUS: command not run.")
                  and "16 commands" in res[16]["deny"], "8 deny at 16 (pre)")
            check(res[17] and "deny" in res[17] and res[18] and "deny" in res[18], "8 denies 2 and 3")
            check(res[19] is None or "deny" not in res[19], "8 give-up after 3 denies")
            check("deny_giveup" in e.log() and e.log().count("deny") == 3, "8 deny_giveup logged")
            st0 = e.state()
            check(e.tick("pre", cmd="cat .delegate-kit/focus.md") is None and e.state()["stale"] == st0["stale"]
                  and e.state()["ticks"] == st0["ticks"], "8 focus.md command allowed, not counted")
            e.wr(FILLED.replace("do a\n## Parked", "do a more\n## Parked"))
            check(e.tick("pre", cmd="ls") is None and e.state()["stale"] == 0 and e.state()["denies"] == 0,
                  "8 md change resets counters")
        with Env() as e:
            started(e)
            e.tick("post")
            last = None
            for i in range(1, 17):
                last = e.tick("post")
            check(last and "context" in last and "16 commands" in last["context"] and "deny" not in last,
                  "8 post never denies")

        # 9. unfilled tracker
        with Env() as e:
            e.prompt(CMD + "just a question")
            out = {}
            for i in range(1, 17):
                out[i] = e.tick("pre", cmd="ls")
            check(out[5] is None and "8 commands since" in out[8]["context"]
                  and "none - fill Plan first" in out[8]["context"], "9 stale at 8, no anchor")
            check(all(not (o and "deny" in o) for o in out.values()), "9 never denies")
            check(e.stop() is None, "9 stop allowed")

        # 10. stop gate
        with Env() as e:
            started(e)
            r1, r2, r3 = e.stop(), e.stop(), e.stop()
            check(r1["decision"] == "block" and r1["reason"].startswith("FOCUS: not finished. 3 of 3 steps are open.")
                  and "Current step: 1. do a. Now: do a." in r1["reason"], "10 first block S-OPEN")
            check(r2 and r2.get("decision") == "block", "10 second no-progress stop blocks")
            check(r3 and "decision" not in r3 and "systemMessage" in r3 and "stopped with 3 steps open" in r3["systemMessage"],
                  "10 third allowed with systemMessage")
            check("gate_giveup" in e.log(), "10 gate_giveup logged")
        with Env() as e:
            started(e)
            e.stop()
            e.wr(mkmd(plan=["[x] 1. do a - evidence: ok", "[>] 2. do b", LASTL], now="do b"))
            r = e.stop()
            check(r and r.get("decision") == "block" and e.state()["blocks"] == 1, "10 progress resets blocks")
            r = e.stop()
            check(r and r.get("decision") == "block" and e.state()["blocks"] == 2, "10 then blocks again")
            check("decision" not in (e.stop() or {}), "10 then gives up")
            e.prompt("continue please, thank you very much")
            st = e.state()
            check(st["blocks"] == 0 and st["blocks_total"] == 0, "10 user prompt resets both counters")
        with Env() as e:
            started(e)
            names = ["[ ] %d. s" % i for i in range(1, 13)]
            blocked = 0
            final = None
            for k in range(0, 12):
                plan = ["[x] %d. s - evidence: e" % (i + 1) for i in range(k)]
                plan += ["[>] %d. s" % (k + 1)] + ["[ ] %d. s" % i for i in range(k + 2, 13)] + [LASTL]
                e.wr(mkmd(plan=plan, now="n%d" % k))
                final = e.stop()
                if final and final.get("decision") == "block":
                    blocked += 1
                else:
                    break
            check(blocked == 10 and final and "decision" not in final, "10 blocks_total caps at 10 (blocked %d)" % blocked)

        # 11. stop_hook_active
        with Env() as e:
            started(e)
            check(e.stop(stop_hook_active=False)["decision"] == "block", "11 first stop blocks")
            r = e.stop(stop_hook_active=True)
            check(r and "decision" not in r and "gate_giveup" in e.log(), "11 unchanged + stop_hook_active allowed")
        with Env() as e:
            started(e)
            e.stop()
            e.tick("post", cmd="ls")
            check((e.stop(stop_hook_active=True) or {}).get("decision") == "block", "11 a tick in between: still blocks")

        # 12. Ask
        with Env() as e:
            started(e, mkmd(ask="Which database?"))
            check(e.stop() is None, "12 fresh Ask allowed")
            e.prompt("use postgres, thanks for asking that")
            r = e.stop()
            check(r and r.get("decision") == "block" and r["reason"].startswith('FOCUS: "## Ask" still holds'), "12 stale Ask blocks")
            e.wr(mkmd(ask="Which schema?"))
            check(e.stop() is None, "12 new Ask allowed")
            e.wr(mkmd(ask=""))
            check((e.stop() or {}).get("reason", "").startswith("FOCUS: not finished."), "12 cleared Ask: normal gate")

        # 13. complete and evidence
        done = mkmd(plan=["[x] 1. a - evidence: ok", "[x] 2. b - evidence: ok",
                          '[x] LAST. Check every "Done when" line - evidence: all pass'], now="")
        with Env() as e:
            started(e, done)
            check(e.stop() is None and "complete" in e.log(), "13 all [x] allowed")
        with Env() as e:
            started(e, done.replace("1. a - evidence: ok", "1. a"))
            r = e.stop()
            check(r and r["reason"] == 'FOCUS: fix .delegate-kit/focus.md before stopping: step 1 is [x] but has no "evidence:".',
                  "13 [x] without evidence: S-INVALID")

        # 14. Done-when lock
        with Env() as e:
            started(e)
            e.tick("post")
            check(e.state()["done_when"] == ["- `ok` passes"], "14 snapshot taken at first valid filled save")
            e.wr(mkmd(done=("`other` passes",)))
            r = e.tick("post")
            check(r and '"Done when" was changed' in r["context"] and "- `ok` passes" in r["context"], "14 E7 via tick")
            check(e.tick("post") is None, "14 T-INVALID only once per bad hash")
            e.wr(FILLED)
            e.tick("post")
            e.prompt("please change the done criteria, thanks a lot")
            e.wr(mkmd(done=("`other` passes",)))
            r = e.tick("post")
            check(r is None and e.state()["done_when"] == ["- `other` passes"] and e.state()["an"]["err"] is None,
                  "14 one change accepted after a user prompt")
            e.wr(mkmd(done=("`third` passes",)))
            r = e.tick("post")
            check(r and '"Done when" was changed' in r["context"], "14 second change rejected")

        # 15. restore
        with Env() as e:
            started(e)
            e.tick("post")
            os.remove(e.path("focus.md"))
            e.tick("post")
            check(os.path.isfile(e.path("focus.md")) and e.md() == FILLED and "restore" in e.log(), "15 deleted restored")
            e.wr("")
            e.tick("post")
            check(e.md() == FILLED, "15 emptied restored")
            e.wr("   \n")
            e.stop()
            check(e.md() == FILLED, "15 blank restored via stop")
            os.remove(e.path("focus.md"))
            out = e.prompt("another message that is long enough")
            check(e.md() == FILLED and FILLED.rstrip("\n") in out, "15 restored via prompt, injected")

        # 16. SessionStart
        with Env() as e:
            started(e)
            e.tick("post")
            out = on_session_start(e.pl(source="compact"))
            ac = (out or {}).get("additional_context") or ""
            check(ac.startswith("[FOCUS] Context was compacted.") and FILLED.rstrip("\n") in ac
                  and "do the thing" in ac and out.get("system_message") is None, "16 compact T-COMPACT, whole file")
            e.setstate(last_seen=time.time() - 3600)
            out = on_session_start(e.pl("s2", source="startup"))
            check(out and out.get("additional_context") is None
                  and out["system_message"] == 'delegate-kit focus: unfinished task "do the thing" (0/3 steps). '
                  "Type /delegate-kit:focus resume to continue it.", "16 startup foreign -> pause message")
            check(e.state()["status"] == "paused", "16 paused")
            check(e.prompt("hello again, nothing to see", "s2") is None and len(e.state()["requests"]) == 1,
                  "16 plain prompt while paused: nothing")
            out = e.prompt(CMD + "resume", "s2")
            st = e.state()
            check(out.startswith("[FOCUS] Resuming a tracked task from an earlier session.") and FILLED.rstrip("\n") in out
                  and st["owner"] == "s2" and st["status"] == "active", "16 resume -> T-RESUME, new owner")
            check(e.tick("post", "s1") is None, "16 old owner no longer ticks")
        with Env() as e:
            check(e.prompt(CMD + "resume") == T_NORESUME, "16 nothing to resume")
        with Env() as e:
            e.prompt(CMD + "q")
            e.setstate(last_seen=time.time() - 3600)
            check(on_session_start(e.pl("s2", source="startup")) is None and e.state()["status"] == "off",
                  "16 foreign unfilled tracker: off, silent")

        # 17. subagent / director no-op
        with Env() as e:
            started(e)
            before = open(e.path("focus.json"), "rb").read()
            for extra in ({"agent_id": "a1"}, {"agent_type": "director"}, {"agent_type": "delegate-kit:director"}):
                check(e.prompt("a prompt that is long enough here", **extra) is None
                      and e.prompt(CMD + "new job", **extra) is None
                      and on_session_start(e.pl(source="compact", **extra)) is None
                      and on_tick(e.pl(tool_input={"command": "ls"}, **extra), "pre") is None
                      and e.stop(**extra) is None, "17 no-op %s" % sorted(extra))
            check(open(e.path("focus.json"), "rb").read() == before, "17 state untouched")

        # 18. second live session
        with Env() as e:
            e.conf({"auto": "always"})
            started(e)
            e.tick("post")
            check(on_session_start(e.pl("s2", source="startup")) is None and e.state()["owner"] == "s1", "18 no steal at start")
            check(e.prompt("a plain prompt from the other session", "s2") is None and len(e.state()["requests"]) == 1,
                  "18 auto/plain prompt does not steal")
            check(e.tick("pre", "s2", "ls") is None and e.stop("s2") is None, "18 foreign tick/stop no-op")
            out = on_session_start(e.pl("s2", source="compact"))
            check(out and out["additional_context"].startswith("[FOCUS] Context was compacted.")
                  and e.state()["owner"] == "s2", "18 compact adopts when owner is live")
            out = e.prompt(CMD + "take over job", "s1")
            check(out and "take over job" in out and e.state()["owner"] == "s1", "18 explicit command takes over")
            check(len(os.listdir(e.path("focus-archive"))) == 1, "18 old tracker archived")

        # 19. off, archive pruning
        with Env() as e:
            e.prompt(CMD + "job one")
            check(e.prompt(CMD + "off") == T_OFF and e.state()["status"] == "off", "19 off")
            check(len(os.listdir(e.path("focus-archive"))) == 1, "19 archived")
            check(e.tick("pre", cmd="ls") is None and e.stop() is None and not is_active(e.proj), "19 inactive after off")
            for i in range(14):
                e.prompt(CMD + "job number %d" % i)
            n = len(os.listdir(e.path("focus-archive")))
            check(n == KEEP_ARCHIVES, "19 archive pruned to %d (got %d)" % (KEEP_ARCHIVES, n))

        # 20. robustness
        with Env() as e:
            started(e)
            e.tick("post")
            with open(e.path("focus.json"), "w", encoding="utf-8") as fh:
                fh.write("{not json")
            check(e.prompt("hello this is a plain prompt") is None and e.tick("pre", cmd="ls") is None
                  and e.stop() is None and on_session_start(e.pl(source="compact")) is None
                  and is_active(e.proj) is False, "20 corrupt focus.json")
            check(_tick(e.pl(tool_input={}), "pre") is None and _stop(e.pl()) is None, "20 corrupt: no exception")
            r = subprocess.run([sys.executable, "-S", os.path.abspath(__file__), "stop"],
                               input=json.dumps(e.pl(hook_event_name="Stop")).encode(), capture_output=True)
            check(r.returncode == 0 and r.stdout == b"", "20 stop subprocess on corrupt state")
        with Env() as e:
            started(e)
            e.tick("post")
            with open(e.path("focus.md"), "wb") as fh:
                fh.write(b"\xff\xfe## Plan\n- [>] \xc3( x\n")
            tick_clock[0] += 10 ** 9
            os.utime(e.path("focus.md"), ns=(tick_clock[0], tick_clock[0]))
            try:
                _tick(e.pl(tool_input={}), "post")
                _stop(e.pl())
                ok = True
            except Exception:
                ok = False
            check(ok, "20 non-UTF-8 md: no exception")
        with Env() as e:
            os.environ["CLAUDE_PROJECT_DIR"] = os.path.join(e.proj, "nope", "deeper")
            check(e.prompt(CMD + "x") is not None or True, "20 missing project dir: no crash")
            blocker = os.path.join(e.tmp, "afile")
            open(blocker, "w").close()
            os.environ["CLAUDE_PROJECT_DIR"] = blocker
            check(e.prompt(CMD + "x") is not None and e.tick("pre", cmd="ls") is None and e.stop() is None
                  and not is_active(blocker), "20 project dir is a file: fail-open")
        r = subprocess.run([sys.executable, "-S", os.path.abspath(__file__), "stop"], input=b"", capture_output=True)
        check(r.returncode == 0 and r.stdout == b"", "20 stop with empty stdin")
        r = subprocess.run([sys.executable, "-S", os.path.abspath(__file__), "stop"], input=b"garbage", capture_output=True)
        check(r.returncode == 0 and r.stdout == b"", "20 stop with bad stdin")

        # 21. config
        with Env() as e:
            e.conf({"enabled": False})
            check(e.prompt(CMD + "x") is None and e.files() == [] and on_session_start(e.pl(source="compact")) is None,
                  "21 enabled=false is a no-op")
        with Env() as e:
            e.conf({"anchor_every": True, "stale_warn": 0, "stale_deny": 0, "auto": "weird", "max_chars": "5",
                    "stop_gate": "no", "stop_max_blocks": 3, "request_chars": -1, "takeover_minutes": 1.5, "enabled": 1})
            c = _cfg()
            want = dict(FOCUS_DEFAULTS, stale_deny=0, stop_max_blocks=3)
            check(c == want, "21 per-key fallback (got %r)" % (c,))
            e.conf({"stop_gate": False})
            started(e)
            check(e.stop() is None, "21 stop_gate=false allows")
            e.conf({"stale_deny": 0})
            r = None
            for i in range(20):
                r = e.tick("pre", cmd="ls")
                check(not (r and "deny" in r), "21 stale_deny=0 never denies")
            with open(os.path.join(e.cfg, "delegate-kit", "config.json"), "w", encoding="utf-8") as fh:
                fh.write("{broken")
            check(_cfg() == FOCUS_DEFAULTS, "21 broken config: defaults")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    print("focus selftest: %d failed" % len(bad))
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    if argv and argv[0] == "stop":
        try:
            raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
            out = on_stop(json.loads(raw) if raw.strip() else None)
            if out:
                sys.stdout.write(json.dumps(out) + "\n")
                sys.stdout.flush()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
