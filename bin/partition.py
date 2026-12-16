#!/usr/bin/env python3
"""partition.py - a cheap, deterministic *suggestion* for splitting work across subagents.

    python bin/partition.py map   --wu wus.json [--repo .] [--out partition.map.json]
    python bin/partition.py plan  --map partition.map.json [--budget 100000] [--out partition.json]
    python bin/partition.py check --plan partition.json [--after --base <sha>] [--write]
    python bin/partition.py show  <cluster-id> --plan partition.json
    python bin/partition.py worktrees --plan partition.json --layer N --root DIR [--repo .]
    python bin/partition.py join      --plan partition.json --layer N [--repo .] [--remove-worktrees]
    python bin/partition.py auto  --wu wus.json [--repo .] [--out-dir DIR]
    python bin/partition.py calibrate --bench bench.json [...] --plan partition.json [...] [--out FILE]
    python bin/partition.py --selftest      # exits non-zero on any mismatch

A planning agent runs `auto` once, reads the table, and overrides it with
judgment. Output is advisory: warnings never change the exit code, and `check`
accepts a partition.json that an agent has hand-edited (the cluster `files`
lists are the source of truth there: to merge two clusters, merge their `wus`
and `files` lists; to strike a false hit, delete its entry).

`plan` and `auto` read <config>/delegate-kit/calibration.json (written by `calibrate`,
config = $CLAUDE_CONFIG_DIR or ~/.claude) when it exists; explicit flags override it.

wus.json is a list of
  {"id","title","kind":"build|apply|wire|verify|fix|research",
   "seeds":{"symbols":[],"patterns":[],"paths":[],"globs":[],"additive":[]},
   "depends_on":[],"readonly":false}
Optional fields: "size":"small|medium|large", and "delivers":"<deliverable>" — the reviewable
unit this WU ships in (one branch/MR per deliverable, stacked ship-oldest-first; WUs sharing a
name form one deliverable). Deliverables are planned when some WU declares "delivers" or with
--deliverables, which buckets clusters by directory prefix (AUTO_DELIVERABLES: review the split) or,
when there is no clean split, emits one implicit "main" deliverable. Otherwise the plan is unchanged.
The plan gains a "deliverables" section: an ordered list of {name, clusters, tags, branch, base,
layers, primary_files} — each deliverable's base is the previous deliverable's branch; the first
bases on base_sha.

Isolation. Every planned file touch has a mode: `exclusive` (default) or `additive` (Markdown
files, paths/globs a WU lists in seeds.additive (they also seed the WU), and `--additive GLOB`).
Code files are never additive unless declared. `--isolation shared` (default) plans as always.
`--isolation worktree` lets clusters whose only overlaps are additive touches share a layer; each
cluster then gets a branch (dk/<run>/<Wn>) and the plan a `join` section. Run `worktrees` to create
one git worktree per cluster of a layer (layer 0 from base_sha, later layers from the integration
worktree's HEAD), the executers commit there, and `join` (run in the integration worktree) cherry-picks
each cluster's new commits in order. A conflict in additive files only is resolved by a 3-way union
(`git merge-file --union`); any other conflict aborts that cluster's pick (exit 1, nothing half-applied).

Stdlib only, Python >= 3.8. Runs git with argument lists (never a shell).
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import time

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "hooks"))  # checkout layout
import kitdir  # noqa: E402  (installed: beside this file)

VERSION = 1

# ---------------------------------------------------------------- constants

EXCLUDE_DIRS = {
    "node_modules": "vendored", "vendor": "vendored", "vendored": "vendored",
    "third_party": "vendored", "bower_components": "vendored",
    "dist": "dist", "build": "dist", "out": "dist", "target": "dist",
    ".next": "dist", ".nuxt": "dist", "coverage": "dist",
    ".git": "meta", ".hg": "meta", ".svn": "meta", ".venv": "meta",
    "venv": "meta", "__pycache__": "meta", ".tox": "meta",
    ".mypy_cache": "meta", ".pytest_cache": "meta", ".idea": "meta",
    ".vscode": "meta", ".delegate-kit": "meta", "graphify-out": "meta",
    ".serena": "meta",
}
LOCK_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "go.sum", "poetry.lock", "pipfile.lock", "gemfile.lock", "composer.lock",
    "cargo.lock", "bun.lockb", "uv.lock", "pdm.lock",
}
LOCK_EXT = (".lock", ".min.js", ".min.css", ".map")

LANG = {
    ".py": "python", ".pyi": "python", ".js": "js", ".jsx": "js", ".mjs": "js",
    ".cjs": "js", ".ts": "ts", ".tsx": "ts", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".cs": "csharp", ".rb": "ruby",
    ".php": "php", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp",
    ".hpp": "cpp", ".swift": "swift", ".scala": "scala", ".sh": "shell",
    ".bash": "shell", ".ps1": "powershell", ".sql": "sql", ".lua": "lua",
    ".md": "docs", ".rst": "docs", ".txt": "docs", ".adoc": "docs",
    ".json": "config", ".yml": "config", ".yaml": "config", ".toml": "config",
    ".ini": "config", ".cfg": "config", ".html": "web", ".css": "web",
    ".scss": "web", ".vue": "web", ".svelte": "web",
}
NON_CODE = {"docs", "config", "web", "sql"}
HASH_COMMENT = {"python", "shell", "ruby", "config", "powershell"}

TEST_RE = re.compile(
    r"(^|/)(tests?|Tests?|__tests__|specs?|e2e)(/|$)"
    r"|(^|/)(test_[^/]*|[^/]*_test\.[^/]+|[^/]*\.(test|spec)\.[^/]+|[^/]*_spec\.[^/]+"
    r"|[^/]*Tests?\.(java|kt|cs|scala|swift|php))$")
TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs", "e2e"}
GENERIC_STEMS = {"__init__", "index", "mod", "main", "lib"}

# Sizing model, fitted to bin/bench.py measurements of real executers (peak = max per-request
# input context). Refit overhead/hop_tokens with `calibrate`. The defaults are not the best fit
# to the 8 short build agents measured (45000/700 fits them slightly better); hop_tokens is kept
# near the per-call growth of long agents (1.3-2.6k/call) so long clusters still read OVERSIZE.
#   est_hops   = hops_base (skipped for research-only clusters) + sum over WUs/files by kind:
#                  build  : per planned new file hops_new_small / hops_new / hops_new_large by the
#                           WU's optional "size" (small|medium|large, default medium);
#                           existing code files: the first costs the size hops when the WU creates
#                           no new file (hops_edit when it does), each further one hops_edit;
#                           docs files (markdown etc.) hops_doc_per_file
#                  apply/wire : hops_per_file (hops_doc_per_file for docs) per file + hits / hits_per_hop
#                  build/apply/wire : + hops_doc_base once per WU that touches any existing docs file
#                  fix    : hops_fix_per_file per file + hits / hits_per_hop, + hops_fix_verify per WU
#                  verify : hops_verify per verify WU (its files are not read)
#                  research : hops_research_per_file per file, + hops_research_base per WU
#   est_output = every build WU writes size_{small,medium,large}_tokens x output_factor: once per
#                planned new file, or once for the WU when it creates none (existing files only)
#   est_tokens = overhead + est_hops * hop_tokens + output_in_peak * est_output  (written content
#                and heredocs stay in context, so they count toward the peak)
#   est_cum_input = est_hops * (overhead + est_tokens) / 2; est_cost prices it as 95% cache
#   reads + 5% cache writes, plus est_output at the output price (price_* are $/MTok).
DEFAULTS = {
    "budget": 100000, "overhead": 30000, "hop_tokens": 1500, "hops_base": 6, "output_in_peak": 0.5,
    "hops_new_small": 8, "hops_new": 20, "hops_new_large": 30, "hops_edit": 3, "hops_per_file": 3, "hits_per_hop": 4,
    "hops_verify": 15, "hops_doc_per_file": 2, "hops_doc_base": 6,
    "hops_fix_per_file": 5, "hops_fix_verify": 6,
    "hops_research_per_file": 2, "hops_research_base": 8,
    "size_small_tokens": 3000, "size_medium_tokens": 12000, "size_large_tokens": 40000, "output_factor": 1.5,
    "price_in": 2.0, "price_out": 10.0, "price_cw": 2.5, "price_cr": 0.2,
    "fanout": 15, "low_util": 0.25, "single_max_files": 15,
}
KINDS = ("build", "apply", "wire", "verify", "fix", "research")
# `calibrate` only refits these two, and clamps them to these bounds.
CALIB_KEYS = ("overhead", "hop_tokens")
CALIB_BOUNDS = {"overhead": (10000, 80000), "hop_tokens": (500, 6000)}
CALIB_MIN_ROWS = 10
CACHE_WRITE_SHARE = 0.05

# ---------------------------------------------------------------- utilities


SIZE_HOPS = {"small": "hops_new_small", "medium": "hops_new", "large": "hops_new_large"}
SIZE_TOKENS = {"small": "size_small_tokens", "medium": "size_medium_tokens", "large": "size_large_tokens"}


def nat_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


_GLOB_CACHE = {}


def glob_cached(g):
    rx = _GLOB_CACHE.get(g)
    if rx is None:
        rx = _GLOB_CACHE[g] = glob_rx(g)
    return rx


def has_wild(g):
    return any(c in g for c in "*?")


def is_additive_path(path, globs):
    """Additive file touch: Markdown always, anything else only when a declared glob/path covers it."""
    if path.lower().endswith(".md"):
        return True
    for g in globs:
        g = posix(g)
        if glob_cached(g).match(path) or (not has_wild(g) and path.startswith(g.rstrip("/") + "/")):
            return True
    return False


def posix(p):
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def fmt_k(n):
    n = int(n)
    if n >= 1000:
        return "%dk" % (n // 1000) if n % 1000 == 0 else "%.1fk" % (n / 1000.0)
    return str(n)


def clip(s, n=170):
    return s if len(s) <= n else s[: n - 3] + "..."


def esc_ere(s):
    return re.sub(r"([.^$*+?(){}\[\]|\\])", r"\\\1", s)


def ere_compatible(p):
    """True if pattern `p` means the same as a Python regex and as a POSIX ERE (what
    `git grep -E` speaks). Python-only syntax says False: groups starting `(?` (lookarounds,
    inline flags, named groups), lazy/possessive quantifiers, and a backslash before a letter
    or digit (class escapes like d/w/s/b, backreferences). The caller scans those in Python."""
    i, n = 0, len(p)
    in_class = False
    while i < n:
        c = p[i]
        if c == "\\":
            if i + 1 >= n or p[i + 1].isalnum():
                return False
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
            if p[i + 1:i + 2] == "^":
                i += 1
            if p[i + 1:i + 2] == "]":
                i += 1
        elif c == "(" and p[i + 1:i + 2] == "?":
            return False
        elif c in "*+?}" and p[i + 1:i + 2] in ("?", "+"):
            return False
        i += 1
    return True


def run_git(args, cwd):
    cmd = ["git", "-c", "core.quotepath=off", "--no-pager"] + list(args)
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return 127, ""
    return p.returncode, (p.stdout or "").replace("\r", "")


def find_root(repo):
    repo = os.path.abspath(repo)
    rc, out = run_git(["rev-parse", "--show-toplevel"], repo)
    if rc == 0 and out.strip():
        return os.path.normpath(out.strip().split("\n")[0]), True
    return repo, False


def git_head(root):
    rc, out = run_git(["rev-parse", "HEAD"], root)
    return out.strip() if rc == 0 else ""


def classify(path):
    """None for a normal file, else 'vendored'|'dist'|'lock'|'meta'."""
    parts = path.split("/")
    for seg in parts[:-1]:
        cat = EXCLUDE_DIRS.get(seg)
        if cat:
            return cat
    low = parts[-1].lower()
    if low in LOCK_NAMES or low.endswith(LOCK_EXT):
        return "lock"
    return None


def lang_of(path):
    return LANG.get(os.path.splitext(path)[1].lower(), "other")


def write_json(path, obj):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        die("cannot read %s %s: %s" % (what, path, e))


def read_object(path, what):
    data = read_json(path, what)
    if not isinstance(data, dict):
        die("%s must be a JSON object" % what)
    return data


def die(msg, code=2):
    sys.stderr.write("partition: %s\n" % msg)
    sys.exit(code)


# ---------------------------------------------------------------- repo access


class Repo(object):
    def __init__(self, root, is_git, skip=()):
        self.root = root
        self.is_git = is_git
        self.skip = set(skip)  # the wus file itself is input, not code
        self._files = None
        self._cache = {}

    def files(self):
        """Non-excluded existing files, POSIX paths relative to root."""
        if self._files is not None:
            return self._files
        out = []
        if self.is_git:
            rc, txt = run_git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], self.root)
            if rc == 0:
                names = [n for n in txt.split("\0") if n]
            else:
                names = self._walk()
        else:
            names = self._walk()
        for n in names:
            n = posix(n)
            if classify(n) is None and n not in self.skip and os.path.isfile(os.path.join(self.root, n)):
                out.append(n)
        self._files = sorted(set(out))
        return self._files

    def _walk(self):
        res = []
        for dp, dns, fns in os.walk(self.root):
            dns[:] = [d for d in dns if d not in EXCLUDE_DIRS]
            for fn in fns:
                res.append(os.path.relpath(os.path.join(dp, fn), self.root))
        return res

    def _lines(self, path):
        if path in self._cache:
            return self._cache[path]
        lines = None
        try:
            full = os.path.join(self.root, path)
            if os.path.getsize(full) <= 2 * 1024 * 1024:
                with open(full, "rb") as f:
                    data = f.read()
                if b"\0" not in data[:8192]:
                    lines = data.decode("utf-8", "replace").replace("\r", "").split("\n")
        except OSError:
            pass
        self._cache[path] = lines
        return lines

    def grep(self, patterns):
        """[(path, lineno, text)] for lines matching any of `patterns`. Patterns that mean the
        same as Python regex and ERE go to `git grep -E`; the rest (Python-only syntax), and
        everything when git is unavailable or fails, are scanned in Python."""
        if not patterns:
            return []
        ere = [p for p in patterns if ere_compatible(p)] if self.is_git else []
        py = [p for p in patterns if p not in ere]
        res = []
        if ere:
            args = ["grep", "-n", "-I", "-E", "--untracked", "--no-color"]
            for p in ere:
                args += ["-e", p]
            rc, out = run_git(args, self.root)
            if rc in (0, 1):
                for ln in out.split("\n"):
                    m = re.match(r"^(.+?):(\d+):(.*)$", ln)
                    if m:
                        res.append((posix(m.group(1)), int(m.group(2)), m.group(3)))
            else:
                py = list(patterns)
        if py:
            rxs = []
            for p in py:
                try:
                    rxs.append(re.compile(p))
                except re.error:
                    pass
            seen = set((path, ln) for path, ln, _ in res)
            for path in self.files() if rxs else ():
                lines = self._lines(path)
                if not lines:
                    continue
                for i, text in enumerate(lines, 1):
                    if (path, i) not in seen and any(rx.search(text) for rx in rxs):
                        res.append((path, i, text))
            res.sort(key=lambda r: (r[0], r[1]))
        return res


# ---------------------------------------------------------------- map


def norm_name(s):
    return re.sub(r"[_\-. ]", "", s.lower())


def test_base(path):
    name = os.path.splitext(posix(path).split("/")[-1])[0]
    name = re.sub(r"\.(test|spec)$", "", name)
    name = re.sub(r"^test_|_test$|_spec$", "", name)
    name = re.sub(r"Tests?$", "", name)
    return norm_name(name)


def source_stem(path):
    parts = path.split("/")
    stem = os.path.splitext(parts[-1])[0]
    if stem in GENERIC_STEMS and len(parts) > 1:
        stem = parts[-2]
    return stem


def glob_rx(g):
    g = posix(g)
    out, i = "", 0
    while i < len(g):
        c = g[i]
        if g.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if g.startswith("**", i):
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def is_comment(text, lang):
    t = text.strip()
    if not t:
        return False
    if t.startswith(("//", "/*", "*", "<!--", '"""', "'''", "--", ";")):
        return True
    if t.startswith("#"):
        return t[:2] == "# " or (lang in HASH_COMMENT and (len(t) == 1 or t[1] in "#!"))
    return False


def build_wu_hits(repo, wu, warns):
    seeds = wu["seeds"]
    hits, excluded, planned = {}, {"hits": 0, "files": set()}, []
    matchers, gpats = [], []
    for s in seeds["symbols"]:
        matchers.append(re.compile(r"(?<!\w)%s(?!\w)" % re.escape(s)))
        gpats.append(esc_ere(s))
    for p in seeds["patterns"]:
        try:
            matchers.append(re.compile(p))
            gpats.append(p)
        except re.error as e:
            warns.append({"code": "INPUT", "cluster": "", "msg": clip("%s: bad pattern %r skipped (%s)" % (wu["id"], p, e))})
    if matchers:
        for path, ln, text in repo.grep(gpats):
            cat = classify(path)
            if cat == "meta" or path in repo.skip:
                continue
            if not any(m.search(text) for m in matchers):
                continue
            if cat:
                excluded["hits"] += 1
                excluded["files"].add(path)
                continue
            h = hits.setdefault(path, {"hits": 0, "hit_lines": [], "all_lines": [], "comment_hits": 0, "via": set()})
            h["hits"] += 1
            h["all_lines"].append(ln)
            if len(h["hit_lines"]) < 5:
                h["hit_lines"].append(ln)
            if is_comment(text, lang_of(path)):
                h["comment_hits"] += 1
            h["via"].add("grep")
    files = repo.files()
    fset = set(files)
    add_seeds = [posix(x) for x in (seeds.get("additive") or [])]
    for p in list(seeds["paths"]) + [x for x in add_seeds if not has_wild(x)]:
        p = posix(p).rstrip("/")
        if not p:
            continue
        if p in fset:
            found = [p]
        else:
            found = [f for f in files if f.startswith(p + "/")]
            if not found and os.path.isfile(os.path.join(repo.root, p)) and classify(p) is None:
                found = [p]
        if not found:
            planned.append(p)
        for f in found:
            h = hits.setdefault(f, {"hits": 0, "hit_lines": [], "all_lines": [], "comment_hits": 0, "via": set()})
            h["via"].add("path")
    for g in list(seeds["globs"]) + [x for x in add_seeds if has_wild(x)]:
        rx = glob_rx(g)
        found = [f for f in files if rx.match(f)]
        if not found:
            planned.append(posix(g))
        for f in found:
            h = hits.setdefault(f, {"hits": 0, "hit_lines": [], "all_lines": [], "comment_hits": 0, "via": set()})
            h["via"].add("glob")
    return hits, excluded, sorted(set(planned))


def file_static(repo, path, all_lines, bpt, window=15):
    full = os.path.join(repo.root, path)
    try:
        size = os.path.getsize(full)
        if size > 8 * 1024 * 1024:
            lines = max(1, size // 40)
        else:
            with open(full, "rb") as f:
                data = f.read()
            lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    except OSError:
        return None
    tok = int(-(-size // bpt))
    narrow = tok
    if all_lines and lines:
        covered = set()
        for ln in all_lines:
            covered.update(range(max(1, ln - window), min(lines, ln + window) + 1))
        narrow = min(tok, int(len(covered) * (float(size) / lines) / bpt) + 1)
    return {"lines": lines, "bytes": size, "tokens_est": tok, "tokens_narrow": narrow, "lang": lang_of(path)}


# A line only counts as an import when it starts (after whitespace) with an import construct.
IMPORT_LINE = (r"^\s*(?:import\b|from\b|require\s*\(|(?:const|let|var)\b[^=\n]*=\s*require\s*\("
               r"|use\b|#\s*include\b|@import\b)")


def find_importers(repo, finfo, warns, cap):
    targets = {}
    cands = sorted(p for p, i in finfo.items()
                   if not i["is_test"] and i["lang"] not in NON_CODE and i["lines"] > 0)
    if len(cands) > cap:
        warns.append({"code": "INPUT", "cluster": "", "msg": "importer scan limited to %d of %d files (--max-importer-files)" % (cap, len(cands))})
        cands = cands[:cap]
    for p in cands:
        stem = source_stem(p)
        if len(stem) >= 3:
            targets.setdefault(stem, []).append(p)
    stems = sorted(targets)
    imp = collections.defaultdict(set)
    for k in range(0, len(stems), 40):
        chunk = stems[k:k + 40]
        pat = "(import|require|from|use|include).*(%s)" % "|".join(esc_ere(s) for s in chunk)
        rxs = [(s, re.compile(IMPORT_LINE + r".*(?<!\w)%s(?!\w)" % re.escape(s))) for s in chunk]
        for path, ln, text in repo.grep([pat]):
            if classify(path) is not None or len(text) > 600:
                continue
            for s, rx in rxs:
                if rx.search(text):
                    for tgt in targets[s]:
                        if tgt != path:
                            imp[tgt].add(path)
    for p in cands:
        lst = sorted(imp.get(p, ()))
        finfo[p]["importers_n"] = len(lst)
        finfo[p]["importers"] = lst[:20]


def map_tests(repo, finfo):
    allf = repo.files()
    tests = [f for f in allf if TEST_RE.search(f)]
    tset = set(tests)
    by_base = collections.defaultdict(list)
    for t in tests:
        by_base[test_base(t)].append(t)

    def strip_dir(d):
        segs = [s for s in d.split("/") if s]
        if segs and segs[0] in ("src", "lib", "app"):
            segs = segs[1:]
        return [s for s in segs if s not in TEST_DIRS]

    by_dir = collections.defaultdict(list)
    for t in tests:
        by_dir["/".join(strip_dir(os.path.dirname(t)))].append(t)
    pending = {}
    for p, info in sorted(finfo.items()):
        if p in tset:
            info["is_test"] = True
            info["tests"] = [p]
            continue
        info["is_test"] = False
        if info["lang"] in NON_CODE or info["lang"] == "other":
            info["tests"] = []
            continue
        found = sorted(by_base.get(norm_name(source_stem(p)), []))[:6]
        if not found:
            d = "/".join(strip_dir(os.path.dirname(p)))
            if d:
                found = sorted(by_dir.get(d, []))[:6]
        info["tests"] = found
        if not found:
            pending[p] = source_stem(p)
    # tier 3: a test file that mentions the module name
    stems = sorted(set(s for s in pending.values() if len(s) >= 3))[:200]
    hitmap = collections.defaultdict(collections.Counter)
    for k in range(0, len(stems), 40):
        chunk = stems[k:k + 40]
        rxs = [(s, re.compile(r"(?<!\w)%s(?!\w)" % re.escape(s))) for s in chunk]
        for path, ln, text in repo.grep(["|".join(esc_ere(s) for s in chunk)]):
            if path in tset and len(text) < 600:
                for s, rx in rxs:
                    if rx.search(text):
                        hitmap[s][path] += 1
    for p, s in pending.items():
        c = hitmap.get(s)
        if c:
            finfo[p]["tests"] = [t for t, _ in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:4]]


def load_graph(root, head):
    """Digest of graphify-out/graph.json or None. An unusable graph is skipped with a warning."""
    gp = os.path.join(root, "graphify-out", "graph.json")
    if not os.path.isfile(gp):
        return None
    try:
        size = os.path.getsize(gp)
        with open(gp, encoding="utf-8", errors="replace") as f:
            raw = f.read()
        mm = re.search(r'"built_at_commit"\s*:\s*"([^"]*)"', raw)
        commit = mm.group(1) if mm else ""
        cpath = None
        if commit:
            cpath = os.path.join(root, ".delegate-kit", "cache", "graphify-%s.json" % re.sub(r"[^0-9A-Za-z]", "", commit)[:40])
            if os.path.isfile(cpath):
                try:
                    with open(cpath, encoding="utf-8") as f:
                        dg = json.load(f)
                    if dg.get("src_size") == size and dg.get("version") == VERSION:
                        return finish_graph(dg, commit, head)
                except (OSError, ValueError):
                    pass
        data = json.loads(raw)
        del raw
        dg = graph_digest(data, root, commit, size)
        if cpath:
            try:
                write_json(cpath, dg)
            except OSError:
                pass
        return finish_graph(dg, commit, head)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        # ValueError covers JSONDecodeError; the rest are a graph.json of the wrong shape
        sys.stderr.write("partition: ignoring unusable graph %s (%s: %s)\n" % (
            posix(gp), type(e).__name__, clip(str(e), 80)))
        return None


def graph_digest(data, root, commit, size):
    node_file, votes = {}, collections.defaultdict(collections.Counter)
    for n in data.get("nodes", []):
        sf = n.get("source_file")
        if not sf or not isinstance(sf, str):
            continue
        sf = posix(sf)
        if os.path.isabs(sf):
            try:
                sf = posix(os.path.relpath(sf, root))
            except ValueError:
                continue
        node_file[n.get("id")] = sf
        if n.get("community") is not None:
            votes[sf][n["community"]] += 1
    community = {}
    for f, c in votes.items():
        best = sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))[0][0]
        community[f] = best
    coupling = collections.Counter()
    for l in data.get("links") or data.get("edges") or []:
        a, b = node_file.get(l.get("source")), node_file.get(l.get("target"))
        if a and b and a != b:
            try:
                w = float(l.get("weight", 1))
            except (TypeError, ValueError):
                w = 1.0
            coupling[tuple(sorted((a, b)))] += w
    top = sorted(coupling.items(), key=lambda kv: (-kv[1], kv[0]))[:20000]
    return {"version": VERSION, "built_at_commit": commit, "src_size": size, "community": community,
            "coupling": [[a, b, round(w, 2)] for (a, b), w in top]}


def finish_graph(dg, commit, head):
    stale = True
    if commit and head:
        stale = not (head.startswith(commit) or commit.startswith(head))
    return {"community": dg["community"], "coupling": dg["coupling"], "built_at_commit": commit, "stale": stale}


def build_map(wus, repo, args):
    warns = []
    head = git_head(repo.root) if repo.is_git else ""
    wu_out, finfo, lines_by_file = [], {}, collections.defaultdict(set)
    for wu in wus:
        hits, excluded, planned = build_wu_hits(repo, wu, warns)
        for p, h in hits.items():
            lines_by_file[p].update(h["all_lines"])
        if not hits and not planned:
            warns.append({"code": "INPUT", "cluster": "", "msg": "%s: seeds matched no files" % wu["id"]})
        if wu["kind"] not in KINDS:
            warns.append({"code": "INPUT", "cluster": "", "msg": clip("%s: unknown kind %r (want %s), treated as apply" % (wu["id"], wu["kind"], "|".join(KINDS)))})
        if wu.get("size_bad") is not None:
            warns.append({"code": "INPUT", "cluster": "", "msg": clip("%s: invalid size %r (want small|medium|large), using medium" % (wu["id"], wu["size_bad"]))})
        entry = {
            "id": wu["id"], "title": wu["title"], "kind": wu["kind"], "size": wu.get("size", "medium"),
            "readonly": wu["readonly"],
            "depends_on": wu["depends_on"], "seeds": wu["seeds"], "planned": planned,
            "excluded": {"hits": excluded["hits"], "files": len(excluded["files"])},
            "hits": {p: {"hits": h["hits"], "hit_lines": h["hit_lines"], "comment_hits": h["comment_hits"],
                         "via": sorted(h["via"])} for p, h in sorted(hits.items())},
        }
        if wu.get("delivers"):
            entry["delivers"] = wu["delivers"]  # map entries keep their exact shape when undeclared
        wu_out.append(entry)
    for p in sorted(lines_by_file.keys() | set(p for w in wu_out for p in w["hits"])):
        st = file_static(repo, p, sorted(lines_by_file.get(p, ())), args.bpt)
        if st:
            finfo[p] = st
    for w in wu_out:
        for p in [p for p in w["hits"] if p not in finfo]:
            del w["hits"][p]
    map_tests(repo, finfo)
    find_importers(repo, finfo, warns, args.max_importer_files)
    graph = {"used": False}
    coupling = []
    dg = load_graph(repo.root, head)
    if dg:
        graph = {"used": True, "built_at_commit": dg["built_at_commit"], "stale": dg["stale"]}
        for p in finfo:
            if p in dg["community"]:
                finfo[p]["community"] = dg["community"][p]
        coupling = [c for c in dg["coupling"] if c[0] in finfo and c[1] in finfo]
    return {"version": VERSION, "root": posix(repo.root), "git": repo.is_git, "head": head,
            "bytes_per_token": args.bpt, "graph": graph, "coupling": coupling,
            "wus": wu_out, "files": finfo, "input_warnings": warns}


def load_wus(path):
    data = read_json(path, "wus file")
    if isinstance(data, dict):
        data = data.get("wus", [])
    if not isinstance(data, list) or not data:
        die("%s must be a non-empty JSON list of work units" % path)
    out, seen = [], set()
    for i, w in enumerate(data):
        if not isinstance(w, dict) or not w.get("id"):
            die("work unit #%d has no id" % (i + 1))
        wid = str(w["id"])
        if wid in seen:
            die("duplicate work unit id %s" % wid)
        seen.add(wid)
        seeds = w.get("seeds") or {}
        kind = str(w.get("kind") or "apply").lower()
        size = w.get("size")
        size_bad = None
        if size is None:
            size = "medium"
        else:
            size = str(size).strip().lower()
            if size not in SIZE_HOPS:
                size_bad, size = str(w.get("size")), "medium"
        wseeds = {k: [str(x) for x in (seeds.get(k) or [])] for k in ("symbols", "patterns", "paths", "globs")}
        if seeds.get("additive"):  # only when declared, so existing maps keep their exact shape
            wseeds["additive"] = [str(x) for x in seeds["additive"]]
        delivers = w.get("delivers")
        delivers = _slug(delivers) if delivers is not None and str(delivers).strip() else None
        out.append({
            "id": wid, "title": str(w.get("title") or wid), "kind": kind,
            "size": size, "size_bad": size_bad,
            "readonly": bool(w.get("readonly", False)),
            "depends_on": [str(d) for d in (w.get("depends_on") or [])],
            "seeds": wseeds,
            **({"delivers": delivers} if delivers else {}),
        })
    return out


# ---------------------------------------------------------------- plan


def hits_per_hop_of(params):
    """params["hits_per_hop"] if it is a positive number, else the default (never divide by 0)."""
    try:
        v = float(params.get("hits_per_hop"))
    except (TypeError, ValueError):
        return float(DEFAULTS["hits_per_hop"])
    return v if v > 0 else float(DEFAULTS["hits_per_hop"])  # NaN and <= 0 fall through


def output_tokens(files, params, kinds, sizes, wu_ids=()):
    """est_output (tokens a cluster writes): per build WU, size tokens x output_factor once per
    planned new file, or once for the WU when it creates no new file."""
    per_file = collections.defaultdict(float)  # planned file index -> best size tokens
    has_new = set()
    for i, f in enumerate(files):
        if not f.get("planned"):
            continue
        for w in f.get("wus") or []:
            if kinds.get(w) == "build":
                has_new.add(w)
                per_file[i] = max(per_file[i], params[SIZE_TOKENS.get(sizes.get(w), "size_medium_tokens")])
    out_tok = sum(per_file.values())
    for w in (wu_ids or kinds):
        if kinds.get(w) == "build" and w not in has_new:
            out_tok += params[SIZE_TOKENS.get(sizes.get(w), "size_medium_tokens")]
    return out_tok * params["output_factor"]


def estimate(files, params, wu_ids=(), kinds=None, sizes=None):
    """Sizing numbers only, from WU kinds (see DEFAULTS). `files` entries carry "wus", "hits",
    "planned", "lang"; `kinds` maps WU id -> kind (unknown or missing ids count as apply); `sizes`
    maps WU id -> small|medium|large for build WUs (missing or unknown count as medium)."""
    kinds = kinds or {}
    sizes = sizes or {}
    hops = 0.0
    hph = hits_per_hop_of(params)
    if not wu_ids or any(kinds.get(w) != "research" for w in wu_ids):
        hops += float(params["hops_base"])
    for w in wu_ids:
        k = kinds.get(w)
        if k == "verify":
            hops += params["hops_verify"]
        elif k == "fix":
            hops += params["hops_fix_verify"]
        elif k == "research":
            hops += params["hops_research_base"]
    new_wus, doc_wus, first_code = set(), set(), {}
    for i, f in enumerate(files):
        for w in f.get("wus") or []:
            if f.get("planned"):
                new_wus.add(w)
            elif f.get("lang") == "docs":
                doc_wus.add(w)
            else:
                first_code.setdefault(w, i)
    for i, f in enumerate(files):
        best = 0.0
        doc = f.get("lang") == "docs"
        for w in f.get("wus") or [None]:
            k = kinds.get(w, "apply")
            if k == "verify":
                continue
            if k == "research":
                h = params["hops_research_per_file"]
            elif k == "build":
                if f.get("planned"):
                    h = params[SIZE_HOPS.get(sizes.get(w), "hops_new")]
                elif doc:
                    h = params["hops_doc_per_file"]
                elif first_code.get(w) == i and w not in new_wus:
                    h = params[SIZE_HOPS.get(sizes.get(w), "hops_new")]
                else:
                    h = params["hops_edit"]
            elif k == "fix":
                h = params["hops_fix_per_file"] + f.get("hits", 0) / hph
            else:
                h = (params["hops_doc_per_file"] if doc else params["hops_per_file"]) + f.get("hits", 0) / hph
            best = max(best, h)
        hops += best
    for w in doc_wus:
        if kinds.get(w, "apply") not in ("verify", "fix", "research"):
            hops += params["hops_doc_base"]
    out = output_tokens(files, params, kinds, sizes, wu_ids)
    return int(params["overhead"] + hops * params["hop_tokens"] + params["output_in_peak"] * out), int(round(hops))


def cost_model(files, params, est, hops, kinds=None, sizes=None, wu_ids=()):
    """est_output / est_cum_input / est_cost for a cluster whose estimate() gave (est, hops)."""
    out_tok = int(output_tokens(files, params, kinds or {}, sizes or {}, wu_ids))
    cum = int(hops * (params["overhead"] + est) / 2.0)
    cost = (cum * (CACHE_WRITE_SHARE * params["price_cw"] + (1 - CACHE_WRITE_SHARE) * params["price_cr"])
            + out_tok * params["price_out"]) / 1e6
    return {"est_output": out_tok, "est_cum_input": cum, "est_cost": round(cost, 3)}


def fmt_usd(c):
    return "$%.2f" % c if c < 100 else "$%d" % round(c)


def reaches(deps, a, b, seen=None):
    """True if a depends (transitively) on b."""
    seen = seen if seen is not None else set()
    for d in deps.get(a, ()):
        if d == b:
            return True
        if d not in seen:
            seen.add(d)
            if reaches(deps, d, b, seen):
                return True
    return False


def compute_layers(ids, deps, warns):
    state, lay = {}, {}

    def visit(w):
        if w in lay:
            return lay[w]
        state[w] = 1
        best = 0
        for d in deps.get(w, ()):
            if state.get(d) == 1:
                warns.append({"code": "DEP_CYCLE", "cluster": "", "msg": "dependency cycle %s -> %s ignored" % (w, d)})
                continue
            best = max(best, visit(d) + 1)
        state[w] = 2
        lay[w] = best
        return best

    for w in ids:
        visit(w)
    return lay


def build_plan(m, p):
    params = {k: p[k] for k in DEFAULTS}
    params["source"] = p.get("source") or {"calibration": None, "flags": []}
    warns = list(m.get("input_warnings", []))
    wus = m["wus"]
    byid = {w["id"]: w for w in wus}
    ids = sorted(byid, key=nat_key)
    finfo = m["files"]
    isolation = p.get("isolation") or "shared"
    wtree = isolation == "worktree"
    gadd = [posix(g) for g in (p.get("additive") or [])]

    def touch_additive(w, f):
        """Is WU w's touch of file f additive (Markdown, or declared by the WU / --additive)?"""
        return is_additive_path(f, list(byid[w]["seeds"].get("additive") or []) + gadd)

    def writes(w):
        return not (w["readonly"] or w["kind"] in ("verify", "research"))

    fileset = {}
    for w in wus:
        s = set(w["hits"].keys())
        s.update(w["planned"])
        fileset[w["id"]] = s
    wset = {w["id"]: (fileset[w["id"]] if writes(w) else set()) for w in wus}

    deps = {}
    for w in wus:
        ds = []
        for d in w["depends_on"]:
            if d not in byid:
                warns.append({"code": "INPUT", "cluster": "", "msg": "%s depends_on unknown id %s (ignored)" % (w["id"], d)})
            elif d != w["id"] and d not in ds:
                ds.append(d)
        deps[w["id"]] = ds
    declared = {k: list(v) for k, v in deps.items()}

    holders = collections.defaultdict(set)
    for wid, s in fileset.items():
        for f in s:
            holders[f].add(wid)
    interfaces = []
    for f in sorted(holders):
        hs = set(w for w in holders[f] if byid[w]["kind"] != "research")
        builders = sorted((w for w in hs if byid[w]["kind"] == "build"), key=nat_key)
        if len(hs) >= 2 and builders:
            interfaces.append({"path": f, "wus": sorted(hs, key=nat_key), "builders": builders})
    inferred = []

    def add_edge(consumer, builder, why):
        if builder in deps[consumer] or consumer == builder:
            return
        if reaches(deps, builder, consumer):
            warns.append({"code": "INTERFACE_NOT_FIRST", "cluster": "",
                          "msg": clip("%s shares %s with %s but %s depends on %s; ordering left to you" % (consumer, why, builder, builder, consumer))})
            return
        deps[consumer].append(builder)
        inferred.append([consumer, builder])

    for itf in interfaces:
        for c in itf["wus"]:
            if byid[c]["kind"] not in ("build", "research"):
                for b in itf["builders"]:
                    add_edge(c, b, itf["path"])
    for w in ids:
        if byid[w]["kind"] == "verify" and not declared[w]:
            for o in ids:
                if byid[o]["kind"] != "verify" and o != w:
                    add_edge(w, o, "(verify runs last)")
    lay = compute_layers(ids, deps, warns)

    parent = {w: w for w in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a in ids:
        for b in ids:
            if a < b and lay[a] == lay[b]:
                sh = wset[a] & wset[b]
                if wtree:  # additive-only overlaps do not make a conflict edge
                    sh = [f for f in sh if not (touch_additive(a, f) and touch_additive(b, f))]
                if sh:
                    parent[find(b)] = find(a)
    groups = collections.defaultdict(list)
    for w in ids:
        groups[(lay[w], find(w))].append(w)
    ordered = sorted(groups.values(), key=lambda g: (lay[g[0]], nat_key(g[0])))
    nlayers = (max(lay.values()) + 1) if lay else 0
    layers = [[] for _ in range(nlayers)]
    clusters = []
    for i, g in enumerate(ordered, 1):
        g = sorted(g, key=nat_key)
        cid = "C%d" % i
        layers[lay[g[0]]].append(cid)
        paths = set()
        for w in g:
            paths |= fileset[w]
        wpaths = set()
        for w in g:
            wpaths |= wset[w]
        ents = []
        for f in paths:
            info = finfo.get(f)
            e = {"path": f, "hits": 0, "hit_lines": [], "lines": 0, "tokens_est": 0, "w": f in wpaths}
            held = [w for w in g if f in fileset[w]]
            e["mode"] = "additive" if held and all(touch_additive(w, f) for w in held) else "exclusive"
            if info is None:
                e["planned"] = True
            else:
                e.update({"lines": info["lines"], "bytes": info["bytes"], "tokens_est": info["tokens_est"],
                          "tokens_narrow": info["tokens_narrow"], "lang": info["lang"]})
                if info.get("importers_n"):
                    e["importers_n"] = info["importers_n"]
                    e["importers"] = info["importers"]
                if "community" in info:
                    e["community"] = info["community"]
            hl, comment, wl = set(), 0, []
            for w in g:
                h = byid[w]["hits"].get(f)
                if h:
                    e["hits"] += h["hits"]
                    comment += h["comment_hits"]
                    hl.update(h["hit_lines"])
                    wl.append(w)
            e["hit_lines"] = sorted(hl)[:5]
            e["wus"] = wl or [w for w in g if f in fileset[w]]
            if e["hits"] and info is not None:
                if info["lang"] == "docs":
                    e["suspect"] = "docs"
                elif comment == e["hits"]:
                    e["suspect"] = "comments"
            ents.append(e)
        ents.sort(key=lambda e: (-e["hits"], e["path"]))
        tests = set()
        for f in paths:
            info = finfo.get(f)
            if info:
                tests.update(info.get("tests", []))
        tests = sorted(tests)
        gk = {w: byid[w]["kind"] for w in g}
        gs = {w: byid[w].get("size") for w in g}
        est, hops = estimate(ents, params, g, gk, gs)
        titles = [byid[w]["title"] for w in g]
        taggable = [w for w in g if gk[w] != "research"]
        cl = {
            "id": cid, "title": titles[0] if len(g) == 1 else "%s (+%d)" % (titles[0], len(g) - 1),
            "wus": g, "commit_tag": "[%s]" % taggable[0] if taggable else None, "layer": lay[g[0]],
            "files": ents, "tests": tests,
            "est_tokens": est, "est_hops": hops, "siblings": [],
            "readonly": not any(writes(byid[w]) for w in g),
            "verify": all(byid[w]["kind"] == "verify" for w in g),
            "research": not taggable,
            "isolation": isolation,
        }
        cl.update(cost_model(ents, params, est, hops, gk, gs, g))
        clusters.append(cl)
    for c in clusters:
        c["siblings"] = [o for o in layers[c["layer"]] if o != c["id"]]

    overlap, counts = {}, {}
    for a in ids:
        for b in ids:
            if a < b and not (byid[a]["readonly"] and byid[b]["readonly"]) and "research" not in (byid[a]["kind"], byid[b]["kind"]):
                sh = sorted(fileset[a] & fileset[b])
                if sh:
                    overlap.setdefault(a, {})[b] = sh[:20]
                    counts.setdefault(a, {})[b] = len(sh)
    coup = {}
    if m.get("coupling"):
        owner = collections.defaultdict(set)
        for wid, s in fileset.items():
            for f in s:
                owner[f].add(wid)
        for a, b, wt in m["coupling"]:
            for x in owner.get(a, ()):
                for y in owner.get(b, ()):
                    if x != y:
                        k1, k2 = sorted((x, y), key=nat_key)
                        coup.setdefault(k1, {})[k2] = round(coup.get(k1, {}).get(k2, 0) + wt, 1)
    allp = set()
    for wid, s in fileset.items():
        if byid[wid]["kind"] != "verify":
            allp |= s
    alle = []
    for f in sorted(allp):
        e = {"path": f, "planned": f not in finfo, "wus": [w for w in ids if f in fileset[w]],
             "hits": sum(byid[w]["hits"].get(f, {}).get("hits", 0) for w in ids)}
        if f in finfo:
            e["lang"] = finfo[f]["lang"]  # as in the per-cluster entries, so docs cost as docs
        alle.append(e)
    ak = {w: byid[w]["kind"] for w in ids}
    asz = {w: byid[w].get("size") for w in ids}
    sest, shops = estimate(alle, params, ids, ak, asz)
    scost = cost_model(alle, params, sest, shops, ak, asz, ids)
    plan = {
        "version": VERSION, "base_sha": m.get("head", ""), "budget": params["budget"], "params": params,
        "layers": layers, "clusters": clusters, "overlap": overlap, "overlap_counts": counts,
        "interfaces": interfaces, "inferred_deps": inferred, "coupling": coup,
        "single_agent_est": dict({"tokens": sest, "hops": shops, "files": len(allp)}, **scost),
        "graph": m.get("graph", {"used": False}),
        "wus": {w["id"]: {"title": w["title"], "kind": w["kind"], "size": w.get("size", "medium"),
                          "readonly": w["readonly"],
                          "depends_on": declared[w["id"]], "planned": w["planned"],
                          "excluded_hits": w["excluded"]["hits"],
                          "files": sorted(fileset[w["id"]])} for w in wus},
        "input_warnings": warns, "warnings": [],
        "isolation": isolation,
    }
    if p.get("deliverables"):
        plan["auto_deliverables"] = True
    for w in wus:
        if w.get("delivers"):
            plan["wus"][w["id"]]["delivers"] = w["delivers"]
    if wtree:
        run = re.sub(r"[^0-9A-Za-z._-]", "-", str(p.get("run") or (m.get("head") or "")[:8] or "run"))
        plan["run"] = run
        plan["additive_globs"] = gadd
        for c in clusters:
            tag = (c.get("commit_tag") or "").strip("[]") or c["id"]
            c["branch"] = "dk/%s/%s" % (run, re.sub(r"[^0-9A-Za-z._-]", "-", tag))
        plan["join"] = {
            "branch": "dk/%s/integration" % run,
            "order": [c["id"] for c in sorted(clusters, key=lambda c: (c["layer"], nat_key(c["id"])))],
        }
    plan["warnings"] = compute_warnings(plan)
    return plan


# ---------------------------------------------------------------- deliverables

DELIVER_OVERSIZE_FILES = 8  # aggregated primary files per deliverable that triggers DELIVERABLE_OVERSIZE


def _slug(s):
    return re.sub(r"[^0-9a-z._-]+", "-", str(s).strip().lower()).strip("-._") or "x"


def _auto_prefix(c):
    """Nominal layer/slice label of a cluster for auto-bucketing: the most common parent-
    directory segment of its files (kimchi-studio-shaped: 'renderer', 'main', 'e2e');
    root-level files count as 'root'."""
    cnt = collections.Counter()
    for f in c.get("files") or []:
        parts = f["path"].strip("/").split("/")
        cnt[parts[-2] if len(parts) > 1 else "root"] += 1
    return cnt.most_common(1)[0][0] if cnt else "root"


def compute_deliverables(plan):
    """Review units: groups of clusters a human reviews and merges together, stacked
    ship-oldest-first (deliverable i bases on deliverable i-1's branch; the first bases on
    base_sha). Naming precedence: an explicit WU 'delivers' name (conflicting names inside one
    cluster -> sorted-first wins, conflict reported) > auto directory-prefix bucket. When no WU
    declares anything and the buckets don't split cleanly (<2 commit-bearing clusters, or one
    prefix total), everything lands in one implicit 'main' deliverable — zero ceremony.
    Returns (deliverables, conflicts{cluster_id: [declared names]}, auto_fired)."""
    clusters = [c for c in plan.get("clusters") or [] if c.get("commit_tag")]
    wus = plan.get("wus") or {}
    conflicts, names = {}, {}
    for c in clusters:
        declared = sorted({_slug(n) for n in ((wus.get(w) or {}).get("delivers") for w in c["wus"]) if n})
        if len(declared) > 1:
            conflicts[c["id"]] = declared
        names[c["id"]] = declared[0] if declared else None
    explicit = any(names.values())
    for c in clusters:
        if names[c["id"]] is None:
            names[c["id"]] = _auto_prefix(c)
    if not explicit and (len(clusters) < 2 or len(set(names.values())) < 2):
        names = {c["id"]: "main" for c in clusters}
        auto_fired = False
    else:
        auto_fired = not explicit
    groups, seen = [], {}
    for c in sorted(clusters, key=lambda c: (c.get("layer", 0), nat_key(names[c["id"]]))):
        n = names[c["id"]]
        g = seen.get(n)
        if g is None:
            g = seen[n] = {"name": n, "clusters": [], "tags": [], "layers": set(),
                           "files": collections.Counter()}
            groups.append(g)
        g["clusters"].append(c["id"])
        g["tags"].append(c["commit_tag"].strip("[]"))
        g["layers"].add(c.get("layer", 0))
        for f in c.get("files") or []:
            if f.get("w", True):
                g["files"][f["path"]] += 1
    slug = _slug(plan.get("run") or (plan.get("base_sha") or "")[:8] or "run")
    dels, prev = [], None
    for g in groups:
        branch = "dk/%s/%s" % (slug, _slug(g["name"]))
        dels.append({"name": g["name"], "clusters": g["clusters"], "tags": g["tags"],
                     "branch": branch, "base": prev or plan.get("base_sha") or "main",
                     "layers": sorted(g["layers"]), "primary_files": len(g["files"])})
        prev = branch
    return dels, conflicts, auto_fired


# ---------------------------------------------------------------- check


def deliverable_rollup(plan, stats):
    """Roll the after-audit up per deliverable (review unit): tagged commits, files touched
    outside the plan, and same-layer collisions. Every stats key (a commit tag or a WU id)
    is attributed back through its cluster; the residue nothing can be attributed to is
    reported on its own line."""
    tag_cluster = {}
    for c in plan.get("clusters") or []:
        if c.get("commit_tag"):
            tag_cluster[c["commit_tag"].strip("[]")] = c["id"]
        for w in c["wus"]:
            tag_cluster[w] = c["id"]
    lines = ["deliverables (attribution roll-up):"]
    for i, d in enumerate(plan.get("deliverables") or []):
        commits = unplanned = collisions = 0
        own = set(d["clusters"])
        for tag, st in stats.items():
            if tag is None or tag_cluster.get(tag) not in own:
                continue
            commits += st.get("commits", 0)
            unplanned += st.get("unplanned", 0)
            collisions += st.get("collisions", 0)
        verdict = "clean" if not (unplanned or collisions) else "%d unplanned file(s), %d collision(s)" % (
            unplanned, collisions)
        lines.append("  D%d %s [%s] -> %s: %d commit(s), %s" % (
            i + 1, d["name"], ",".join(d["tags"]), d["branch"], commits, verdict))
    loose = stats.get(None) or {}
    if loose.get("commits"):
        lines.append("  (unattributable: %d commit(s) with no tag, or a tag not in the plan)" % loose["commits"])
    return "\n".join(lines)


def normalize(plan):
    """Re-derive layer/siblings/estimates from a (possibly hand-edited) plan."""
    params = dict(DEFAULTS)
    params.update(plan.get("params") or {})
    if hits_per_hop_of(params) != params["hits_per_hop"]:
        sys.stderr.write("partition: plan params hits_per_hop=%r is not > 0; using %g\n" % (
            params["hits_per_hop"], DEFAULTS["hits_per_hop"]))
        params["hits_per_hop"] = DEFAULTS["hits_per_hop"]
    plan["params"] = params
    plan["budget"] = plan.get("budget") or params["budget"]
    clusters = plan.get("clusters") or []
    layers = plan.get("layers")
    if not layers:
        by = collections.defaultdict(list)
        for c in clusters:
            by[c.get("layer", 0)].append(c["id"])
        layers = [by[k] for k in sorted(by)]
        plan["layers"] = layers
    layer_of = {cid: i for i, l in enumerate(layers) for cid in l}
    for c in clusters:
        c["layer"] = layer_of.get(c["id"], c.get("layer", 0))
        c.setdefault("wus", [])
        c.setdefault("files", [])
        c.setdefault("tests", [])
        c["siblings"] = [o for o in (layers[c["layer"]] if c["layer"] < len(layers) else []) if o != c["id"]]
        ver = c.get("verify")
        if plan.get("wus") and c["wus"]:
            ver = all((plan["wus"].get(w) or {}).get("kind") == "verify" for w in c["wus"])
        c["verify"] = bool(ver)
        kinds = {w: (plan.get("wus") or {}).get(w, {}).get("kind") or ("verify" if c["verify"] else "apply")
                 for w in c["wus"]}
        sizes = {w: (plan.get("wus") or {}).get(w, {}).get("size") for w in c["wus"]}
        if plan.get("wus") and c["wus"]:
            taggable = [w for w in c["wus"] if kinds[w] != "research"]
        else:
            taggable = [] if c.get("research") else list(c["wus"])
        c["research"] = bool(c["wus"]) and not taggable
        if c["research"]:
            c["commit_tag"] = None
        else:
            c["commit_tag"] = c.get("commit_tag") or ("[%s]" % sorted(taggable, key=nat_key)[0] if taggable else "")
        if c["research"]:
            kinds = {w: "research" for w in c["wus"]}
        c["est_tokens"], c["est_hops"] = estimate(c["files"], params, c["wus"], kinds, sizes)
        c.update(cost_model(c["files"], params, c["est_tokens"], c["est_hops"], kinds, sizes, c["wus"]))
    return plan


def compute_warnings(plan):
    normalize(plan)
    P = plan["params"]
    budget = plan["budget"]
    clusters = plan["clusters"]
    byc = {c["id"]: c for c in clusters}
    wus = plan.get("wus") or {}
    out = [dict(w) for w in plan.get("input_warnings", [])]

    def warn(code, cid, msg):
        out.append({"code": code, "cluster": cid, "msg": clip(msg)})

    def wpaths(c):
        return set(f["path"] for f in c["files"] if f.get("w", True))

    for c in clusters:
        cid = c["id"]
        if c["est_tokens"] > budget:
            warn("OVERSIZE", cid, "%s est %s tok > budget %s (%d files, %d hops); split it" % (
                cid, fmt_k(c["est_tokens"]), fmt_k(budget), len(c["files"]), c["est_hops"]))
        for f in c["files"]:
            if f.get("tokens_est", 0) > budget:
                warn("MONOLITH", cid, "%s: %s is ~%s tok (> budget); read by hit ranges only" % (
                    cid, f["path"], fmt_k(f["tokens_est"])))
        if not c.get("readonly") and not c["tests"] and not c.get("verify"):
            code_files = [f for f in c["files"] if f.get("w", True) and not f.get("planned")
                          and f.get("lang") not in NON_CODE and f.get("lang") not in (None, "other")]
            if code_files:
                warn("NO_TESTS", cid, "%s: no tests mapped for %s" % (cid, ", ".join(f["path"] for f in code_files[:3])))
        fan = sorted((f for f in c["files"] if f.get("w", True) and f.get("importers_n", 0) >= P["fanout"]),
                     key=lambda f: -f["importers_n"])
        if fan:
            warn("HIGH_FANOUT", cid, "%s: %s" % (cid, ", ".join("%s (%d importers)" % (f["path"], f["importers_n"]) for f in fan[:3])))
        sus = [f for f in c["files"] if f.get("suspect")]
        if sus:
            warn("SUSPECT_HITS", cid, "%s: hits only in docs/comments: %s%s" % (
                cid, ", ".join("%s (%s)" % (f["path"], f["suspect"]) for f in sus[:3]), " +%d more" % (len(sus) - 3) if len(sus) > 3 else ""))
        exc = sum((wus.get(w) or {}).get("excluded_hits", 0) for w in c["wus"])
        inc = sum(f.get("hits", 0) for f in c["files"])
        if exc and exc > inc:
            warn("SUSPECT_HITS", cid, "%s: seeds mostly hit vendored/dist/lock files (%d ignored vs %d kept); seeds too generic?" % (cid, exc, inc))
        if len(clusters) > 1 and not c.get("readonly") and c["est_tokens"] < P["low_util"] * budget:
            warn("LOW_UTIL", cid, "%s est %s tok is only %d%% of budget; consider merging" % (
                cid, fmt_k(c["est_tokens"]), int(100.0 * c["est_tokens"] / budget)))
        for wid in c["wus"]:
            w = wus.get(wid) or {}
            if w.get("planned") and w.get("kind") != "build":
                warn("PLANNED_PATH_MISSING", cid, "%s: %s seeds path(s) that do not exist: %s" % (
                    cid, wid, ", ".join(w["planned"][:3])))

    flagged = set()
    for layer in plan["layers"]:
        for i, a in enumerate(layer):
            for b in layer[i + 1:]:
                ca, cb = byc.get(a), byc.get(b)
                if not ca or not cb:
                    continue
                sh = sorted(wpaths(ca) & wpaths(cb))
                if sh and plan.get("isolation") == "worktree":  # additive-only overlaps join cleanly
                    ma = {f["path"]: f.get("mode") for f in ca["files"]}
                    mb = {f["path"]: f.get("mode") for f in cb["files"]}
                    sh = [f for f in sh if not (ma.get(f) == "additive" and mb.get(f) == "additive")]
                if sh:
                    flagged.add((a, b))
                    warn("PARALLEL_OVERLAP", a, "%s and %s run in parallel (L%d) but both write: %s%s" % (
                        a, b, ca["layer"], ", ".join(sh[:3]), " +%d" % (len(sh) - 3) if len(sh) > 3 else ""))
                ts = sorted(set(ca["tests"]) & set(cb["tests"]))
                if ts:
                    warn("TEST_SHARED", a, "%s and %s (parallel) share tests: %s%s" % (
                        a, b, ", ".join(ts[:3]), " +%d" % (len(ts) - 3) if len(ts) > 3 else ""))

    itf_flagged = set()
    for itf in plan.get("interfaces") or []:
        holders = [c for c in clusters if any(f["path"] == itf["path"] for f in c["files"])]
        bcl = [c for c in clusters if set(c["wus"]) & set(itf["builders"])]
        if not bcl:
            continue
        bl = min(c["layer"] for c in bcl)
        for c in holders:
            if c in bcl or c.get("research"):
                continue
            pair = tuple(sorted((c["id"], bcl[0]["id"])))
            if c["layer"] <= bl and not (c["layer"] == bl and pair in flagged):
                itf_flagged.add((c["id"], bcl[0]["id"]))
                warn("INTERFACE_NOT_FIRST", c["id"], "%s uses interface %s built in %s (L%d) but runs at L%d" % (
                    c["id"], itf["path"], bcl[0]["id"], bl, c["layer"]))
    if wus:
        file_cl = collections.defaultdict(list)
        for c in clusters:
            for f in c["files"]:
                file_cl[f["path"]].append(c["id"])
        agg = collections.defaultdict(list)
        for c in clusters:
            if not any((wus.get(w) or {}).get("kind") == "build" for w in c["wus"]):
                continue
            for f in c["files"]:
                if not f.get("w", True):
                    continue
                for imp in f.get("importers", []):
                    for qid in file_cl.get(imp, ()):
                        q = byc[qid]
                        if q.get("research"):
                            continue
                        if qid != c["id"] and (qid, c["id"]) not in itf_flagged and q["layer"] <= c["layer"] and not (q["layer"] == c["layer"] and (min(qid, c["id"]), max(qid, c["id"])) in flagged):
                            agg[(qid, c["id"])].append(f["path"])
        for (qid, cid), fl in sorted(agg.items()):
            warn("INTERFACE_NOT_FIRST", qid, "%s imports %s built in %s (L%d) but runs at L%d" % (
                qid, ", ".join(sorted(set(fl))[:2]), cid, byc[cid]["layer"], byc[qid]["layer"]))

    dels, dconflicts, dauto = [], {}, False
    plan.pop("deliverables", None)
    if plan.get("auto_deliverables") or any(w.get("delivers") for w in wus.values()):
        dels, dconflicts, dauto = compute_deliverables(plan)
        plan["deliverables"] = dels
    for cid, declared in sorted(dconflicts.items()):
        warn("DELIVERABLE_CONFLICT", cid, "%s: WUs declare different deliverables (%s); assigned '%s'" % (
            cid, ", ".join(declared), declared[0]))
    if dauto and len(dels) > 1:
        warn("AUTO_DELIVERABLES", "", "no WU declared 'delivers'; auto-split into %d deliverables by directory prefix (%s) — review the split" % (
            len(dels), ", ".join(d["name"] for d in dels)))
    for d in dels:
        if d["primary_files"] > DELIVER_OVERSIZE_FILES:
            warn("DELIVERABLE_OVERSIZE", "", "deliverable '%s' aggregates %d primary files (> %d): split it or justify in the report" % (
                d["name"], d["primary_files"], DELIVER_OVERSIZE_FILES))

    g = plan.get("graph") or {}
    if g.get("used") and g.get("stale"):
        warn("GRAPH_STALE", "", "graphify graph built at %s, HEAD differs; community hints may be stale" % (
            (g.get("built_at_commit") or "unknown")[:8]))
    s = plan.get("single_agent_est") or {}
    if s and s.get("tokens", 1 << 60) <= budget and s.get("files", 0) <= P["single_max_files"]:
        warn("SINGLE_AGENT_OK", "", "whole job est %s tok / %d hops, %d files: one executer is enough" % (
            fmt_k(s["tokens"]), s.get("hops", 0), s.get("files", 0)))
    return out


def additive_checker(plan):
    """-> fn(path) -> True when every write touch of `path` in the plan is additive (a path the plan
    does not list counts as additive only if it is Markdown or matches the plan's additive globs)."""
    modes = collections.defaultdict(list)
    for c in plan.get("clusters") or []:
        for f in c.get("files") or []:
            if f.get("w", True):
                modes[f["path"]].append(f.get("mode") == "additive")
    gl = [str(g) for g in (plan.get("additive_globs") or [])]

    def fn(path):
        path = posix(path)
        if path in modes:
            return all(modes[path])
        return is_additive_path(path, gl)
    return fn


def check_after(plan, base, root, stats=None):
    """Audit base..HEAD commits against the plan. Returns (warnings, ncommits, ntagged).

    `stats`, when passed a dict, is filled per commit tag with
    {"commits": int, "unplanned": int(files outside every cluster)}; stats[None] collects
    untagged commits. The caller rolls it up per deliverable (check --after does)."""
    out = []
    rc, txt = run_git(["log", "--name-only", "--format=%x1e%H%x1f%s", "%s..HEAD" % base], root)
    if rc != 0:
        return [{"code": "INPUT", "cluster": "", "msg": "cannot walk %s..HEAD (bad base?)" % base[:12]}], 0, 0
    clusters = plan["clusters"]
    tag_cluster = {}
    for c in clusters:
        if c.get("commit_tag"):
            tag_cluster[c["commit_tag"].strip("[]")] = c["id"]
    for c in clusters:
        for w in c["wus"]:
            tag_cluster[w] = c["id"]
    byc = {c["id"]: c for c in clusters}
    planned = set()
    for c in clusters:
        planned.update(f["path"] for f in c["files"])
        planned.update(c["tests"])
    if stats is not None:
        stats.clear()
        stats[None] = {"commits": 0, "unplanned": 0, "collisions": 0}
        for tag in tag_cluster:
            stats.setdefault(tag, {"commits": 0, "unplanned": 0, "collisions": 0})
    touched = collections.defaultdict(lambda: collections.defaultdict(list))
    untagged, unplanned = [], collections.defaultdict(set)
    ncommits = ntagged = 0
    for rec in txt.split("\x1e")[1:]:
        head, _, rest = rec.partition("\n")
        sha, _, subj = head.partition("\x1f")
        files = [l.strip() for l in rest.split("\n") if l.strip()]
        ncommits += 1
        m = re.match(r"^\[([^\]\s]+)\]", subj)
        tag = m.group(1) if m else None
        if stats is not None:
            stats[tag if tag in tag_cluster else None]["commits"] += 1
        if not tag:
            untagged.append("%s %s" % (sha[:7], subj[:50]))
        elif tag not in tag_cluster:
            untagged.append("%s %s (tag [%s] not in plan)" % (sha[:7], subj[:40], tag))
        else:
            ntagged += 1
        for f in files:
            f = posix(f)
            if classify(f) == "meta":
                continue
            if f not in planned:
                unplanned[tag or "-"].add(f)
                if stats is not None:
                    stats[tag if tag in tag_cluster else None]["unplanned"] += 1
            if tag:
                touched[f][tag].append(sha[:7])
    if untagged:
        out.append({"code": "UNTAGGED", "cluster": "", "msg": clip("%d commit(s) without a plan tag: %s%s" % (
            len(untagged), "; ".join(untagged[:3]), " +%d" % (len(untagged) - 3) if len(untagged) > 3 else ""))})
    for tag, fs in sorted(unplanned.items()):
        fs = sorted(fs)
        out.append({"code": "UNPLANNED", "cluster": tag_cluster.get(tag, ""), "msg": clip("[%s] touched %d file(s) outside every cluster: %s%s" % (
            tag, len(fs), ", ".join(fs[:3]), " +%d" % (len(fs) - 3) if len(fs) > 3 else ""))})
    pairs = collections.defaultdict(list)
    additive = additive_checker(plan) if plan.get("isolation") == "worktree" else (lambda f: False)
    for f, tags in sorted(touched.items()):
        if additive(f):
            continue  # worktree isolation: additive files are unioned at join
        ts = sorted(tags)
        for i, a in enumerate(ts):
            for b in ts[i + 1:]:
                ca, cb = tag_cluster.get(a), tag_cluster.get(b)
                if ca and cb and ca != cb and byc[ca]["layer"] == byc[cb]["layer"]:
                    pairs[(a, b)].append(f)
    for (a, b), fs in sorted(pairs.items()):
        out.append({"code": "COLLISION", "cluster": tag_cluster[a], "msg": clip("[%s] and [%s] (same layer) both touched: %s%s" % (
            a, b, ", ".join(fs[:3]), " +%d" % (len(fs) - 3) if len(fs) > 3 else ""))})
        if stats is not None:
            for t in (a, b):
                if t in stats:
                    stats[t]["collisions"] += 1
    return out, ncommits, ntagged


# ---------------------------------------------------------------- output


def params_source_text(src):
    """Where the sizing constants came from: calibration.json (n=12, 2026-10-06) / defaults, +flags."""
    src = src or {}
    if src.get("calibration"):
        meta = [x for x in ("n=%s" % src["n"] if src.get("n") is not None else "", src.get("date") or "") if x]
        base = "calibration.json" + (" (%s)" % ", ".join(meta) if meta else "")
    else:
        base = "defaults"
    return base + ("+flags" if src.get("flags") else "")


def render(plan, warnings):
    lines = []
    wn = len(plan.get("wus") or {})
    s = plan.get("single_agent_est") or {}
    srcs = params_source_text((plan.get("params") or {}).get("source"))
    lines.append("base %s budget %s | %d WUs -> %d clusters in %d layers | single-agent ~%s tok / %s hops%s | params: %s" % (
        (plan.get("base_sha") or "none")[:8], fmt_k(plan["budget"]), wn, len(plan["clusters"]),
        len(plan["layers"]), fmt_k(s.get("tokens", 0)), s.get("hops", "?"),
        " / %s" % fmt_usd(s["est_cost"]) if "est_cost" in s else "", srcs)
        + (" | isolation: worktree (run %s)" % plan.get("run", "?") if plan.get("isolation") == "worktree" else ""))
    dels = plan.get("deliverables") or []
    if dels:
        lines.append("deliverables (review units; ship oldest-first):")
        for i, d in enumerate(dels):
            lines.append("  D%d %s [%s] %d primary files, L%s | branch %s <- %s" % (
                i + 1, d["name"], ",".join(d["tags"]), d["primary_files"],
                ",".join(str(x) for x in d["layers"]), d["branch"], d["base"]))
    for c in plan["clusters"]:
        lines.append("L%d %s %s %s  %df est %s/%dh%s tests:%d%s%s  %s" % (
            c["layer"], c["id"], c.get("commit_tag") or "[no-commit]", ",".join(c["wus"]), len(c["files"]),
            fmt_k(c["est_tokens"]), c["est_hops"],
            "/" + fmt_usd(c["est_cost"]) if "est_cost" in c else "", len(c["tests"]),
            "  sib:" + ",".join(c["siblings"]) if c["siblings"] else "",
            "  (read-only)" if c.get("readonly") else "", clip(c.get("title", ""), 40)))
    for w in warnings:
        lines.append("WARN %s %s" % (w["code"], w["msg"]))
    return "\n".join(lines)


def cmd_show(a):
    plan = normalize(read_object(a.plan, "plan"))
    key = a.cluster.lower()
    c = next((c for c in plan["clusters"] if c["id"].lower() == key), None)
    if c is None:
        c = next((c for c in plan["clusters"] if a.cluster in c["wus"]), None)
    if c is None:
        die("no cluster %s in %s (have: %s)" % (a.cluster, a.plan, ", ".join(x["id"] for x in plan["clusters"])))
    tag = c.get("commit_tag")
    print("%s %s layer %d | WUs %s | est %s tok / %d hops%s%s" % (
        c["id"], tag or "[no-commit]", c["layer"], ",".join(c["wus"]), fmt_k(c["est_tokens"]), c["est_hops"],
        " / ~%s" % fmt_usd(c["est_cost"]) if "est_cost" in c else "",
        " | read-only" if c.get("readonly") else ""))
    print("title: %s" % c.get("title", ""))
    byc = {x["id"]: x for x in plan["clusters"]}
    if c["siblings"]:
        print("siblings (parallel, do not edit their files; note needs in your handback): " + ", ".join(
            "%s(%s)" % (s, byc[s].get("title", "")[:24]) if s in byc else s for s in c["siblings"]))
    print("files (path  hits  lines  @hit-lines):")
    limit = 40
    for f in c["files"][:limit]:
        if f.get("planned"):
            print("  %s  (new)" % f["path"])
        else:
            print("  %s  hits=%d lines=%d%s%s" % (
                f["path"], f.get("hits", 0), f.get("lines", 0),
                " @" + ",".join(str(x) for x in f.get("hit_lines", [])) if f.get("hit_lines") else "",
                "  [read-only]" if not f.get("w", True) else ""))
    if len(c["files"]) > limit:
        print("  ... +%d more in the plan" % (len(c["files"]) - limit))
    if c.get("branch"):
        print("worktree: %s | branch %s" % (c.get("worktree") or "(not created yet: partition worktrees --plan <plan> --layer %d --root DIR)" % c["layer"], c["branch"]))
        addl = [f["path"] for f in c["files"] if f.get("mode") == "additive" and f.get("w", True)]
        if addl:
            print("additive (appended-to files; keep edits append-only, join unions them): " + ", ".join(addl[:8]) + (" ..." if len(addl) > 8 else ""))
    print("tests: " + (" ".join(c["tests"][:12]) if c["tests"] else "none mapped") + (" ..." if len(c["tests"]) > 12 else ""))
    if tag:
        print("commit: git add <your paths> && git commit -m \"%s <what>\"" % tag)
    else:
        print("commit: none (read-only research: report findings in your handback)")


def dump_warnings_only(ws):
    return "\n".join("WARN %s %s" % (w["code"], w["msg"]) for w in ws)


# ---------------------------------------------------------------- commands


def add_map_args(p):
    p.add_argument("--wu", required=True, help="wus.json")
    p.add_argument("--repo", default=".", help="repository directory (default .)")
    p.add_argument("--bpt", type=int, default=4, help="bytes per token for estimates (default 4)")
    p.add_argument("--max-importer-files", type=int, default=150, dest="max_importer_files")


# (key, type, help). Flag defaults are None so "not given" is distinguishable from "given" (flags
# override calibration.json, which overrides DEFAULTS); the effective default is shown in the help.
def pos_float(s):
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid number: %r" % s)
    if not v > 0:
        raise argparse.ArgumentTypeError("must be > 0 (got %s)" % s)
    return v


PLAN_FLAGS = [
    ("budget", int, "per-agent token budget (sizing input)"),
    ("overhead", int, "base context per agent in tokens; est_tokens = overhead + est_hops * hop_tokens + output_in_peak * est_output"),
    ("hop_tokens", int, "context growth per tool call"),
    ("hops_base", float, "fixed tool calls per cluster (not for research-only clusters)"),
    ("hops_new_small", float, "build WU with \"size\": \"small\": tool calls per planned new file"),
    ("hops_new", float, "build WU, \"size\": \"medium\" or unset: tool calls per planned new file"),
    ("hops_new_large", float, "build WU with \"size\": \"large\": tool calls per planned new file"),
    ("hops_edit", float, "build WU: tool calls per existing file edited"),
    ("hops_per_file", float, "apply/wire WU: tool calls per file, plus hits/--hits-per-hop"),
    ("hits_per_hop", pos_float, "apply/wire/fix WU: seed hits handled per extra tool call"),
    ("hops_verify", float, "verify WU: tool calls per verify WU"),
    ("hops_doc_per_file", float, "docs files (markdown etc.) in apply/wire/build-edit: tool calls per file instead of hops_per_file/hops_edit"),
    ("hops_doc_base", float, "build/apply/wire WU touching any docs file: one-time extra tool calls per WU"),
    ("hops_fix_per_file", float, "fix WU (apply review findings): tool calls per file, plus hits/--hits-per-hop"),
    ("hops_fix_verify", float, "fix WU: verify allowance in tool calls per WU"),
    ("hops_research_per_file", float, "research WU (read-only): tool calls per file"),
    ("hops_research_base", float, "research WU: fixed tool calls per WU"),
    ("size_small_tokens", int, "build: estimated tokens of a small new file (est_output)"),
    ("size_medium_tokens", int, "build: estimated tokens of a medium new file"),
    ("size_large_tokens", int, "build: estimated tokens of a large new file"),
    ("output_factor", float, "est_output = size tokens x this, per new file (once per build WU creating none)"),
    ("output_in_peak", float, "share of est_output that stays in context and counts toward est_tokens"),
    ("fanout", int, "importer count that triggers HIGH_FANOUT"),
    ("low_util", float, "LOW_UTIL below this fraction of budget"),
    ("single_max_files", int, "SINGLE_AGENT_OK up to this many files"),
]


def add_plan_args(p):
    for k, typ, hlp in PLAN_FLAGS:
        p.add_argument("--" + k.replace("_", "-"), type=typ, default=None, dest=k,
                       help="%s (default %s)" % (hlp, "%g" % DEFAULTS[k]))
    p.add_argument("--price", default=None, metavar="IN,OUT,CW,CR",
                   help="$/MTok for est_cost (default %s; est treats input as cache traffic, so IN is unused)"
                   % ",".join("%g" % DEFAULTS[k] for k in ("price_in", "price_out", "price_cw", "price_cr")))
    p.add_argument("--isolation", choices=("shared", "worktree"), default="shared",
                   help="shared (default): one tree, overlapping clusters serialize/merge. worktree: a worktree+branch per "
                        "cluster; clusters overlapping only on additive files share a layer and are joined by cherry-pick")
    p.add_argument("--additive", action="append", default=None, metavar="GLOB",
                   help="file/glob whose touches are additive (repeatable; *.md always is; only used with --isolation worktree)")
    p.add_argument("--run", default=None, metavar="NAME",
                   help="run id in branch names dk/<run>/<Wn> (default: first 8 chars of base_sha)")
    p.add_argument("--deliverables", action="store_true",
                   help="split the plan into review units by directory even when no WU declares \"delivers\"")
    p.add_argument("--calibration", default=None, metavar="FILE",
                   help="calibration.json to load (default <config>/delegate-kit/calibration.json if it exists)")
    p.add_argument("--no-calibration", action="store_true", dest="no_calibration",
                   help="ignore calibration.json, use built-in defaults")


def calibration_path():
    return os.path.join(kitdir.kit_dir(), "calibration.json")


def clamp_calib(k, v):
    lo, hi = CALIB_BOUNDS[k]
    return int(round(min(hi, max(lo, v))))


def load_calibration(path):
    """({key: value} of the refit constants, {"n", "date"} provenance) from a calibration.json, or
    ({}, {}) if absent/unusable."""
    if not os.path.isfile(path):
        return {}, {}
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        vals = {k: clamp_calib(k, float(d[k])) for k in CALIB_KEYS if k in d}
        n = d.get("n_rows", d.get("rows"))
        date = str(d.get("date") or d.get("fitted_at") or "")[:10]
        return vals, {"n": n if isinstance(n, int) else None, "date": date}
    except (OSError, ValueError, TypeError, AttributeError):
        sys.stderr.write("partition: ignoring unreadable calibration file %s\n" % path)
        return {}, {}


def plan_params(a):
    """DEFAULTS < calibration.json < explicit flags. params["source"] records which won."""
    cpath = None
    calib, meta = {}, {}
    if not getattr(a, "no_calibration", False):
        cpath = getattr(a, "calibration", None) or calibration_path()
        calib, meta = load_calibration(cpath)
        if getattr(a, "calibration", None) and not calib:
            die("calibration file %s missing or unusable" % cpath)
    out, flags, calibrated = {}, [], []
    for k in DEFAULTS:
        v = getattr(a, k, None)
        if v is not None:
            flags.append(k)
        elif k in calib:
            v = calib[k]
            calibrated.append(k)
        else:
            v = DEFAULTS[k]
        out[k] = v
    if getattr(a, "price", None):
        try:
            nums = [float(x) for x in a.price.split(",")]
            if len(nums) != 4:
                raise ValueError
        except ValueError:
            die("bad --price %r (want in,out,cache_write,cache_read)" % a.price)
        out.update(zip(("price_in", "price_out", "price_cw", "price_cr"), nums))
        flags += ["price_in", "price_out", "price_cw", "price_cr"]
    out["isolation"] = getattr(a, "isolation", None) or "shared"
    out["additive"] = [posix(g) for g in (getattr(a, "additive", None) or [])]
    out["run"] = getattr(a, "run", None)
    out["deliverables"] = bool(getattr(a, "deliverables", False))
    out["source"] = {"calibration": cpath if calibrated else None, "calibrated": calibrated, "flags": sorted(flags)}
    if calibrated:
        out["source"].update(meta)
    return out


# ---------------------------------------------------------------- calibrate


def tag_of(desc):
    m = re.match(r"^\s*\[([^\]\s]+)\]", desc or "")
    return m.group(1) if m else None


def session_of(ag):
    """Session id an agent row came from: its "session" field, else read from its transcript path
    (.../<sessionId>/subagents/agent-x.jsonl or .../<sessionId>.jsonl)."""
    if ag.get("session"):
        return str(ag["session"])
    parts = posix(str(ag.get("file") or "")).split("/")
    if len(parts) >= 3 and parts[-2] == "subagents":
        return parts[-3]
    return re.sub(r"\.jsonl$", "", parts[-1]) if parts[-1] else ""


def agent_of(ag):
    """Identity of one agent run in a bench row: its "agent_id"/"agentId"/"id" field, else the transcript file
    name (agent-<id>.jsonl); "" when the row carries neither."""
    for k in ("agent_id", "agentId", "id"):
        if ag.get(k):
            return str(ag[k])
    return posix(str(ag.get("file") or "")).split("/")[-1]


MISS_NONE, MISS_MAIN, MISS_EMPTY = 0, 1, 2
MISS_TEXT = {MISS_NONE: "no agent in the bench carries its tag",
             MISS_MAIN: "only the main agent carries its tag (workers are not joined)",
             MISS_EMPTY: "tagged agent has no peak_context or tool_calls (<= 0)"}


def join_report(bench, plan):
    """(rows, misses, unknown). rows: one per plan cluster that has tagged agents in this bench JSON; a
    cluster with several agents is represented by its highest-peak agent (peak and tool calls from the same
    agent). misses: {cluster id: MISS_* code} for the other clusters. unknown: [(tag or None, description)] of
    worker agents whose tag matches no cluster."""
    tag_cluster = {}
    for c in plan.get("clusters") or []:
        for w in c.get("wus") or []:
            tag_cluster[w] = c
        t = (c.get("commit_tag") or "").strip("[]")
        if t:
            tag_cluster[t] = c
    best, miss, unknown = {}, {}, []
    for ag in bench.get("agents") or []:
        tag = tag_of(ag.get("description"))
        c = tag_cluster.get(tag)
        if ag.get("type") == "main":
            if c is not None:
                miss[c["id"]] = max(miss.get(c["id"], MISS_NONE), MISS_MAIN)
            continue
        peak, calls = ag.get("peak_context") or 0, ag.get("tool_calls") or 0
        if c is None:
            unknown.append((tag, str(ag.get("description") or "")))
        elif peak <= 0 or calls <= 0:
            miss[c["id"]] = MISS_EMPTY
        elif c["id"] not in best or peak > best[c["id"]][1]["peak_context"]:
            best[c["id"]] = (c, ag)
    share = ((plan.get("params") or {}).get("output_in_peak"))
    share = DEFAULTS["output_in_peak"] if share is None else share
    rows = [{"cluster": c["id"], "tag": tag_of(ag["description"]), "peak": ag["peak_context"],
             "tool_calls": ag["tool_calls"], "est_peak": c.get("est_tokens"), "est_hops": c.get("est_hops"),
             "out_peak": share * (c.get("est_output") or 0), "session": session_of(ag), "agent": agent_of(ag)}
            for c, ag in best.values()]
    misses = {}
    for c in plan.get("clusters") or []:
        if c["id"] not in best:
            misses[c["id"]] = miss.get(c["id"], MISS_NONE)
    return rows, misses, unknown


def join_rows(bench, plan):
    return join_report(bench, plan)[0]


def fit_line(rows):
    """Least squares (peak - out_peak) = a + b * tool_calls -> (a, b, mean calls, mean net peak), or
    None without any spread in tool calls. out_peak is the plan's est_output share of the peak."""
    n = float(len(rows))
    mx = sum(r["tool_calls"] for r in rows) / n
    my = sum(r["peak"] - r.get("out_peak", 0) for r in rows) / n
    sxx = sum((r["tool_calls"] - mx) ** 2 for r in rows)
    if sxx <= 0:
        return None
    b = sum((r["tool_calls"] - mx) * (r["peak"] - r.get("out_peak", 0) - my) for r in rows) / sxx
    return my - b * mx, b, mx, my


def fit_error(rows, overhead, hop_tokens):
    errs = [overhead + hop_tokens * r["tool_calls"] + r.get("out_peak", 0) - r["peak"] for r in rows]
    rmse = (sum(e * e for e in errs) / len(errs)) ** 0.5
    mape = sum(abs(e) / r["peak"] for e, r in zip(errs, rows)) / len(rows)
    return rmse, mape


def cmd_calibrate(a):
    benches = [read_object(p, "bench json") for p in a.bench]
    plans = [read_object(p, "plan") for p in a.plan]
    if len(plans) not in (1, len(benches)):
        die("give one --plan for all benches, or one per --bench (got %d plans, %d benches)" % (len(plans), len(benches)))
    rows, seen, dups, dups_coarse = [], set(), 0, 0
    plan_misses = {}  # plan index -> {cluster id: MISS_* code}; `joined` holds clusters some bench did join (not misses)
    unknown, joined = [], {}
    for i, b in enumerate(benches):
        pi = 0 if len(plans) == 1 else i
        got, misses, unk = join_report(b, plans[pi])
        for r in got:
            r["source"] = "%s#%d" % (os.path.basename(a.bench[i]), i + 1)
            # the same agent run in two bench files (forked or overlapping runs) must count once; distinct runs
            # with equal numbers are kept. Only a row with no agent identity falls back to (tag, peak, tool calls).
            if r["agent"]:
                key = ("agent", r["session"], r["agent"])
            else:
                key = ("numbers", r["tag"], r["peak"], r["tool_calls"])
            if key in seen:
                dups += 1
                if key[0] == "numbers":
                    dups_coarse += 1
                continue
            seen.add(key)
            rows.append(r)
        pm = plan_misses.setdefault(pi, {})
        for cid, code in misses.items():
            pm[cid] = max(pm.get(cid, MISS_NONE), code)
        joined.setdefault(pi, set()).update(r["cluster"] for r in got)
        unknown += [(a.bench[i], t, d) for t, d in unk]
    out = a.out or calibration_path()
    prev = dict((k, DEFAULTS[k]) for k in CALIB_KEYS)
    prev.update(load_calibration(out)[0])
    print("calibrate: %d joined row(s) from %d bench file(s), %d plan file(s)" % (len(rows), len(benches), len(plans)))
    if dups:
        print("  dropped %d duplicate row(s) (same agent run in more than one bench file%s)" % (
            dups, "; %d had no agent identity, matched on tag, peak and tool calls" % dups_coarse if dups_coarse else ""))
    multi = len(plans) > 1
    for pi in sorted(plan_misses):
        for c in plans[pi].get("clusters") or []:
            code = plan_misses[pi].get(c["id"], MISS_NONE)
            if c["id"] not in joined.get(pi, ()):
                tags = ",".join((c.get("wus") or []) or [(c.get("commit_tag") or "").strip("[]")])
                print("  unjoined: %s%s [%s]: %s" % (os.path.basename(a.plan[pi]) + ":" if multi else "", c["id"], tags, MISS_TEXT[code]))
    for src, t, d in unknown:
        print("  unmatched agent in %s: %s" % (os.path.basename(src), ("tag %s" % t) if t else "no [tag] in description: %s" % d[:40]))
    fit = fit_line(rows) if len(rows) >= CALIB_MIN_ROWS else None
    if fit is None:
        why = ("need >= %d rows" % CALIB_MIN_ROWS) if len(rows) < CALIB_MIN_ROWS else "tool call counts do not vary"
        print("not enough data (%s); nothing changed" % why)
        return
    a0, b0, mx, my = fit
    hop = clamp_calib("hop_tokens", b0)
    raw_ovh = my - hop * mx  # refit the intercept when the slope was clamped
    ovh = clamp_calib("overhead", raw_ovh)
    new = {"overhead": ovh, "hop_tokens": hop}
    clamped = [k for k, raw in (("overhead", raw_ovh), ("hop_tokens", b0)) if new[k] != int(round(raw))]
    for r in rows:
        r["fit_peak"] = ovh + hop * r["tool_calls"] + r["out_peak"]
    e_old = fit_error(rows, prev["overhead"], prev["hop_tokens"])
    e_new = fit_error(rows, ovh, hop)
    print("%-10s %-9s %-9s %-9s %s" % ("cluster", "est_peak", "actual", "fit_peak", "calls est/act"))
    for r in sorted(rows, key=lambda r: (r["source"], nat_key(r["cluster"]))):
        print("%-10s %-9s %-9s %-9s %s/%d" % (
            "%s %s%s" % (r["cluster"], r["tag"], " @" + r["source"] if len(benches) > 1 else ""), fmt_k(r["est_peak"]) if r["est_peak"] else "-",
            fmt_k(r["peak"]), fmt_k(r["fit_peak"]), r["est_hops"] if r["est_hops"] is not None else "-", r["tool_calls"]))
    for k in CALIB_KEYS:
        print("%-10s %6d -> %-6d%s" % (k, prev[k], new[k], "  (clamped to %s..%s)" % CALIB_BOUNDS[k] if k in clamped else ""))
    print("fit error vs actual peak: rmse %s -> %s tok, mean abs %d%% -> %d%%" % (
        fmt_k(e_old[0]), fmt_k(e_new[0]), round(100 * e_old[1]), round(100 * e_new[1])))
    write_json(out, {"version": VERSION, "date": time.strftime("%Y-%m-%d"),
                     "fitted_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "n_rows": len(rows),
                     "rmse": round(e_new[0]), "mean_abs_pct": round(100 * e_new[1], 1),
                     "sessions": sorted(set(r["session"] for r in rows if r["session"])),
                     "overhead": ovh, "hop_tokens": hop, "previous": prev, "clamped": clamped,
                     "data": [{k: r[k] for k in ("cluster", "tag", "source", "session", "peak", "tool_calls", "est_peak", "est_hops")}
                              for r in rows]})
    print("-> %s" % posix(out))


def make_repo(a):
    root, isgit = find_root(a.repo)
    skip = []
    try:
        rel = posix(os.path.relpath(os.path.abspath(a.wu), root))
        if not rel.startswith(".."):
            skip.append(rel)
    except ValueError:
        pass
    return root, isgit, Repo(root, isgit, skip)


def cmd_map(a):
    wus = load_wus(a.wu)
    root, isgit, repo = make_repo(a)
    m = build_map(wus, repo, a)
    write_json(a.out, m)
    nplanned = sum(len(w["planned"]) for w in m["wus"])
    print("map: %d WUs, %d files, %d planned paths, git=%s, graph=%s -> %s" % (
        len(wus), len(m["files"]), nplanned, "yes" if isgit else "no",
        "stale" if m["graph"].get("stale") else "yes" if m["graph"]["used"] else "no", a.out))
    for w in m["input_warnings"]:
        print("WARN %s %s" % (w["code"], w["msg"]))


def cmd_plan(a):
    m = read_object(a.map, "map")
    plan = build_plan(m, plan_params(a))
    write_json(a.out, plan)
    print(render(plan, plan["warnings"]))
    print("-> %s" % a.out)


def cmd_check(a):
    plan = read_object(a.plan, "plan")
    ws = compute_warnings(plan)
    if a.write:
        plan["warnings"] = ws
        write_json(a.plan, plan)
    if not a.after:
        print(render(plan, ws))
    else:
        root, isgit = find_root(".")
        base = a.base or plan.get("base_sha") or ""
        if not isgit:
            print("after: not a git repository, skipped")
        elif not base:
            print("after: no --base and plan has no base_sha, skipped")
        else:
            stats = {}
            aw, n, t = check_after(plan, base, root, stats=stats)
            print("after: %d commit(s) since %s, %d tagged" % (n, base[:8], t))
            dels = plan.get("deliverables") or []
            if dels:
                print(deliverable_rollup(plan, stats))
            print(dump_warnings_only(aw) if aw else "after: no collisions, unplanned files or untagged commits")


def cmd_auto(a):
    wus = load_wus(a.wu)
    root, isgit, repo = make_repo(a)
    out_dir = a.out_dir or os.path.join(root, ".delegate-kit", "partition")
    m = build_map(wus, repo, a)
    plan = build_plan(m, plan_params(a))
    mp, pp = os.path.join(out_dir, "partition.map.json"), os.path.join(out_dir, "partition.json")
    write_json(mp, m)
    write_json(pp, plan)
    print(render(plan, plan["warnings"]))
    print("-> %s (+ partition.map.json)" % posix(pp))


# ---------------------------------------------------------------- worktrees + join

GIT_ENV = dict(GIT_EDITOR="true", GIT_TERMINAL_PROMPT="0")
CONFLICT_MARK = re.compile(rb"^(?:<{7}|>{7})(?: |$)", re.M)  # '=' lines are legal Markdown underlines


def git_run(args, cwd, binary=False):
    """(rc, stdout, stderr) of `git args` in cwd. Text (CR stripped) unless binary. rc 127 if git is missing."""
    cmd = ["git", "-c", "core.quotepath=off", "--no-pager"] + list(args)
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=dict(os.environ, **GIT_ENV))
    except (OSError, ValueError) as e:
        return 127, (b"" if binary else ""), str(e)
    err = p.stderr.decode("utf-8", "replace").replace("\r", "")
    if binary:
        return p.returncode, p.stdout, err
    return p.returncode, p.stdout.decode("utf-8", "replace").replace("\r", ""), err


def same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def worktree_list(root):
    """[{"path", "branch"}] from `git worktree list --porcelain` (branch '' when detached)."""
    rc, out, _ = git_run(["worktree", "list", "--porcelain"], root)
    items = []
    for ln in out.split("\n"):
        if ln.startswith("worktree "):
            items.append({"path": ln[len("worktree "):], "branch": ""})
        elif ln.startswith("branch ") and items:
            items[-1]["branch"] = ln[len("branch "):].replace("refs/heads/", "", 1)
    return items


def branch_exists(root, branch):
    return git_run(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch], root)[0] == 0


def worktree_plan(path):
    plan = read_object(path, "plan")
    if plan.get("isolation") != "worktree" or not all(c.get("branch") for c in plan.get("clusters") or []):
        die("%s was not planned with --isolation worktree (no cluster branches)" % path)
    return plan


def layer_clusters(plan, n):
    """The clusters of layer n in join order (layer, then cluster id)."""
    layers = plan.get("layers") or []
    if not 0 <= n < len(layers):
        die("--layer %d out of range (plan has %d layer(s))" % (n, len(layers)))
    byc = {c["id"]: c for c in plan["clusters"]}
    order = (plan.get("join") or {}).get("order") or []
    ids = sorted(layers[n], key=lambda x: (order.index(x) if x in order else len(order), nat_key(x)))
    return [byc[i] for i in ids if i in byc]


def cmd_worktrees(a):
    plan = worktree_plan(a.plan)
    root, isgit = find_root(a.repo)
    if not isgit:
        die("%s is not a git repository" % a.repo)
    cl = layer_clusters(plan, a.layer)
    base = plan.get("base_sha") or ""
    if a.layer == 0:
        start = base
        if not start:
            die("plan has no base_sha; layer 0 worktrees need one")
    else:
        start = git_head(root)
        if not start:
            die("cannot read HEAD of %s" % root)
        if base and git_run(["merge-base", "--is-ancestor", base, start], root)[0] != 0:
            die("HEAD of %s (%s) does not contain base_sha %s: run from the integration worktree" % (root, start[:8], base[:8]))
    wroot = os.path.abspath(a.root)
    existing = worktree_list(root)
    plan["worktree_root"] = posix(wroot)
    byid = {c["id"]: c for c in plan["clusters"]}
    for c in cl:
        branch = c["branch"]
        path = os.path.join(wroot, c["id"])
        have = next((w for w in existing if w["branch"] == branch), None)
        at_path = next((w for w in existing if same_path(w["path"], path)), None)
        if have:
            path, note = have["path"], "exists"
        elif at_path:
            die("%s is already a worktree on branch %s, not %s" % (path, at_path["branch"] or "(detached)", branch))
        elif os.path.exists(path) and os.listdir(path):
            die("%s exists and is not a worktree" % path)
        else:
            os.makedirs(wroot, exist_ok=True)
            if branch_exists(root, branch):
                rc, _, err = git_run(["worktree", "add", path, branch], root)
            else:
                rc, _, err = git_run(["worktree", "add", "-b", branch, path, start], root)
            if rc != 0:
                die("git worktree add failed for %s: %s" % (c["id"], err.strip()[:300]))
            existing = worktree_list(root)
            note = "created"
        byid[c["id"]]["worktree"] = posix(path)
        print("%s %s %s (%s)" % (c["id"], posix(path), branch, note))
    write_json(a.plan, plan)
    return 0


def union_resolve(root, path, tmp):
    """Resolve conflicted `path` (index stages 1-3) by a 3-way union and `git add` it.
    -> error text, or None on success."""
    stages = {}
    for st in (1, 2, 3):
        rc, data, _ = git_run(["show", ":%d:%s" % (st, path)], root, binary=True)
        if rc == 0:
            stages[st] = data
    if 2 not in stages or 3 not in stages:
        return "%s: added/deleted on one side, cannot union" % path
    files = []
    for st in (2, 1, 3):  # merge-file order: ours, base, theirs (no base stage = both sides added it)
        fp = os.path.join(tmp, "stage%d" % st)
        with open(fp, "wb") as f:
            f.write(stages.get(st, b""))
        files.append(fp)
    rc, merged, err = git_run(["merge-file", "--union", "-p"] + files, root, binary=True)
    if rc < 0 or rc > 127:
        return "%s: git merge-file failed (%s)" % (path, err.strip()[:120])
    if CONFLICT_MARK.search(merged) and not any(CONFLICT_MARK.search(s) for s in stages.values()):
        return "%s: conflict markers remain after union" % path
    with open(os.path.join(root, path), "wb") as f:
        f.write(merged)
    rc, _, err = git_run(["add", "--", path], root)
    return None if rc == 0 else "%s: git add failed (%s)" % (path, err.strip()[:120])


def unmerged_files(root):
    rc, out, _ = git_run(["ls-files", "-u", "-z"], root)
    names = []
    for rec in out.split("\0"):
        if "\t" in rec:
            n = rec.split("\t", 1)[1]
            if n not in names:
                names.append(n)
    return names


def pick_cluster(root, c, additive, tmp):
    """Cherry-pick the commits of cluster c's branch that HEAD does not have yet, in one sequence so
    `cherry-pick --abort` rolls the whole cluster back. -> (n_picked, n_files_unioned, error or None)."""
    branch = c["branch"]
    if not branch_exists(root, branch):
        return 0, 0, "branch %s does not exist (run partition worktrees for layer %d)" % (branch, c["layer"])
    rc, mb, _ = git_run(["merge-base", "HEAD", branch], root)
    if rc != 0:
        return 0, 0, "branch %s shares no history with HEAD" % branch
    rc, out, err = git_run(["rev-list", "--reverse", "--topo-order", "--no-merges", "HEAD.." + branch], root)
    if rc != 0:
        return 0, 0, "cannot list %s commits: %s" % (branch, err.strip()[:200])
    rc, log, _ = git_run(["log", "--format=%B", "%s..HEAD" % mb.strip()], root)
    done = set(re.findall(r"\(cherry picked from commit ([0-9a-f]{40})\)", log))  # -x ledger: join is re-runnable
    shas = [x for x in out.split() if x not in done]
    if not shas:
        return 0, 0, None
    resolved = 0
    rc, _, err = git_run(["cherry-pick", "-x"] + shas, root)
    for _ in range(len(shas) + 2):
        if rc == 0:
            return len(shas), resolved, None
        if git_run(["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"], root)[0] != 0:
            git_run(["cherry-pick", "--abort"], root)
            return 0, 0, "cherry-pick failed: %s" % err.strip()[:300]
        files = unmerged_files(root)
        bad = [f for f in files if not additive(f)]
        if bad or not files:
            git_run(["cherry-pick", "--abort"], root)
            return 0, 0, "conflict in non-additive file(s): %s" % (", ".join(bad[:6]) or "(none listed)")
        for f in files:
            why = union_resolve(root, f, tmp)
            if why:
                git_run(["cherry-pick", "--abort"], root)
                return 0, 0, "additive conflict not resolvable: " + why
            resolved += 1
        if git_run(["diff", "--cached", "--quiet"], root)[0] == 0:  # the union left nothing to commit
            rc, _, err = git_run(["cherry-pick", "--skip"], root)
        else:
            rc, _, err = git_run(["cherry-pick", "--continue"], root)
    git_run(["cherry-pick", "--abort"], root)
    return 0, 0, "cherry-pick did not converge"


def cmd_join(a):
    import tempfile
    plan = worktree_plan(a.plan)
    root, isgit = find_root(a.repo)
    if not isgit:
        die("%s is not a git repository" % a.repo)
    cl = layer_clusters(plan, a.layer)
    if git_run(["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"], root)[0] == 0:
        die("a cherry-pick is already in progress in %s" % root)
    if git_run(["status", "--porcelain", "--untracked-files=no"], root)[1].strip():
        die("%s has uncommitted tracked changes; join needs a clean integration worktree" % root)
    cur = git_run(["symbolic-ref", "--short", "-q", "HEAD"], root)[1].strip()
    if cur and cur in [c["branch"] for c in plan["clusters"]]:
        die("%s is on cluster branch %s: run join in the integration worktree" % (root, cur))
    additive = additive_checker(plan)
    joined = []
    with tempfile.TemporaryDirectory() as tmp:
        for c in cl:
            n, nres, err = pick_cluster(root, c, additive, tmp)
            if err:
                print("join: cluster %s (%s) NOT joined: %s" % (c["id"], c["branch"], err))
                print("join: integration branch left clean at %s (joined before this: %s). Hand back: resolve %s "
                      "by hand or re-plan it as one cluster; re-running join skips what is already joined." % (
                          git_head(root)[:8], ", ".join(joined) or "none", c["id"]))
                return 1
            joined.append(c["id"])
            print("join: %s %s: %s" % (c["id"], c["branch"], "nothing new" if not n else "%d commit(s) picked%s" % (
                n, ", %d additive file(s) unioned" % nres if nres else "")))
    if getattr(a, "remove_worktrees", False):
        live = worktree_list(root)
        for c in cl:
            w = next((w for w in live if w["branch"] == c["branch"] and not same_path(w["path"], root)), None)
            if w:
                rc, _, err = git_run(["worktree", "remove", w["path"]], root)
                print("join: removed worktree %s" % posix(w["path"]) if rc == 0 else
                      "join: could not remove %s (%s)" % (posix(w["path"]), err.strip()[:120]))
    return 0


# ---------------------------------------------------------------- selftest


def _map_wu(wid, kind, files, depends_on=(), readonly=False, size="medium", additive=()):
    """A wus entry of a partition map: `files` is {path: hits} (or a list of planned paths)."""
    planned = list(files) if isinstance(files, (list, tuple)) else []
    hits = {} if planned else {f: {"hits": n, "hit_lines": [], "comment_hits": 0, "via": ["grep"]}
                                for f, n in files.items()}
    return {"id": wid, "title": wid, "kind": kind, "size": size, "readonly": readonly,
            "depends_on": list(depends_on), "seeds": {"additive": list(additive)} if additive else {}, "planned": planned,
            "excluded": {"hits": 0, "files": 0}, "hits": hits}


def _map_file(lang):
    return {"lines": 10, "bytes": 400, "tokens_est": 100, "tokens_narrow": 100, "lang": lang,
            "tests": [], "is_test": False}


def selftest():
    import contextlib
    import io
    import shutil
    import tempfile

    cases = []  # (label, got, want)

    def eq(label, got, want):
        cases.append((label, got, want))

    def quiet(fn, *a):
        """Run fn with stderr captured -> (result or ("exit", code), stderr text)."""
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            try:
                r = fn(*a)
            except SystemExit as e:
                r = ("exit", e.code)
        return r, buf.getvalue()

    # overhead/hop_tokens pinned: they are the fitted defaults and move with every refit
    P = dict(DEFAULTS, overhead=30000, hop_tokens=2000)
    code = {"path": "a.py", "wus": ["W1"], "hits": 8, "lang": "python"}
    code2 = {"path": "b.py", "wus": ["W1"], "hits": 0, "lang": "python"}
    doc = {"path": "a.md", "wus": ["W1"], "hits": 8, "lang": "docs"}
    doc0 = {"path": "a.md", "wus": ["W1"], "hits": 0, "lang": "docs"}
    doc0b = {"path": "b.md", "wus": ["W1"], "hits": 0, "lang": "docs"}
    new = {"path": "n.py", "wus": ["W1"], "hits": 0, "planned": True}
    bld = {"W1": "build"}

    # estimate(): (tokens, hops). hops = hops_base + per-file by kind (+ doc base per WU touching docs);
    # tokens = overhead + hops * hop_tokens + output_in_peak * est_output
    eq("est apply code", estimate([code], P, ["W1"], {"W1": "apply"}), (30000 + 11 * 2000, 11))  # 6 + 3 + 8/4
    eq("est apply docs", estimate([doc], P, ["W1"], {"W1": "apply"}), (30000 + 16 * 2000, 16))  # 6 + 2 + 8/4 + doc base 6
    eq("est wire docs: doc base once per WU", estimate([doc0, doc0b], P, ["W1"], {"W1": "wire"})[1], 16)  # 6 + 2 + 2 + 6
    eq("est build new medium", estimate([new], P, ["W1"], bld, {"W1": "medium"}), (30000 + 26 * 2000 + 9000, 26))
    eq("est build new small", estimate([new], P, ["W1"], bld, {"W1": "small"}), (30000 + 14 * 2000 + 2250, 14))
    eq("est build new large", estimate([new], P, ["W1"], bld, {"W1": "large"}), (30000 + 36 * 2000 + 30000, 36))
    eq("est build 3 new files", estimate([new, dict(new, path="n2.py"), dict(new, path="n3.py")], P, ["W1"], bld,
                                         {"W1": "small"})[1], 30)  # 6 + 3 * 8
    eq("est build edit docs vs code",
       (estimate([doc], P, ["W1"], bld)[1], estimate([code], P, ["W1"], bld)[1]), (14, 26))  # 6 + 2 + 6 ; 6 + 20
    eq("est build edit code, no new file: tokens", estimate([code], P, ["W1"], bld, {"W1": "medium"})[0],
       30000 + 26 * 2000 + 9000)  # est_output counts for existing files too
    eq("est build: first existing code file costs size hops, the rest hops_edit",
       estimate([code, code2], P, ["W1"], bld, {"W1": "medium"})[1], 29)  # 6 + 20 + 3
    eq("est build: with a new file every existing code file costs hops_edit",
       estimate([new, code, code2], P, ["W1"], bld, {"W1": "medium"})[1], 32)  # 6 + 20 + 3 + 3
    eq("est build small: first existing code file costs hops_new_small",
       estimate([code], P, ["W1"], bld, {"W1": "small"})[1], 14)  # 6 + 8
    eq("est build: new + existing + docs", estimate([new, code, doc0, doc0b], P, ["W1"], bld, {"W1": "medium"})[1],
       39)  # 6 + 20 + 3 + 2 + 2 + doc base 6
    eq("est fix has no doc base", estimate([doc], P, ["W1"], {"W1": "fix"})[1], 19)  # 6 + 6 + 5 + 8/4
    eq("est fix", estimate([code], P, ["W1"], {"W1": "fix"})[1], 19)  # 6 + 6 verify + 5 + 8/4
    eq("est verify skips files", estimate([code], P, ["W1"], {"W1": "verify"})[1], 21)  # 6 + 15
    eq("est research-only has no base", estimate([code], P, ["W1"], {"W1": "research"})[1], 10)  # 8 + 2
    eq("est unknown kind = apply", estimate([code], P, ["W1"], {})[1], 11)
    for bad in (0, -3, 0.0, None, "x", float("nan")):
        r, _ = quiet(estimate, [code], dict(P, hits_per_hop=bad), ["W1"], {"W1": "apply"})
        eq("est hits_per_hop=%r guarded" % (bad,), r, (30000 + 11 * 2000, 11))
    eq("est hits_per_hop=2", estimate([code], dict(P, hits_per_hop=2), ["W1"], {"W1": "apply"})[1], 13)

    # output_tokens / cost_model: est_output per new file, once per build WU with none; output_in_peak share
    eq("output: new file", output_tokens([new], P, bld, {"W1": "medium"}, ["W1"]), 18000)
    eq("output: 3 new small files", output_tokens([new, dict(new, path="n2.py"), dict(new, path="n3.py")], P, bld,
                                                  {"W1": "small"}, ["W1"]), 3 * 4500)
    eq("output: existing files only = once per WU", output_tokens([code, code2], P, bld, {"W1": "large"}, ["W1"]), 60000)
    eq("output: new + existing = new files only", output_tokens([new, code], P, bld, {"W1": "medium"}, ["W1"]), 18000)
    eq("output: non-build writes none", output_tokens([code], P, {"W1": "apply"}, {}, ["W1"]), 0)
    eq("output_in_peak scales the peak", estimate([new], dict(P, output_in_peak=1.0), ["W1"], bld, {"W1": "medium"})[0],
       30000 + 26 * 2000 + 18000)
    eq("cost_model est_output", cost_model([new], P, 90000, 26, bld, {"W1": "medium"}, ["W1"])["est_output"], 18000)
    # 95% cache reads at 0.2 + 5% cache writes at 2.5 = 0.315 $/MTok on cum = hops * (overhead + est) / 2
    eq("cost_model cache mix", cost_model([code], P, 70000, 20, {"W1": "apply"}, {}, ["W1"]),
       {"est_output": 0, "est_cum_input": 1000000, "est_cost": 0.315})
    eq("cli rejects --hits-per-hop 0", quiet(main, ["plan", "--map", "x.json", "--hits-per-hop", "0"])[0], ("exit", 2))
    eq("cli rejects --hits-per-hop -1", quiet(main, ["plan", "--map", "x.json", "--hits-per-hop=-1"])[0], ("exit", 2))
    eq("pos_float ok", pos_float("0.5"), 0.5)
    norm, err = quiet(normalize, {"params": {"hits_per_hop": 0}, "clusters": []})
    eq("normalize resets hits_per_hop", norm["params"]["hits_per_hop"], DEFAULTS["hits_per_hop"])
    eq("normalize warns", "hits_per_hop" in err, True)

    # compute_layers(): longest dependency chain, cycles reported and broken
    w = []
    eq("layers chain", compute_layers(["a", "b", "c"], {"a": ["b"], "b": ["c"], "c": []}, w), {"a": 2, "b": 1, "c": 0})
    eq("layers chain has no warnings", w, [])
    eq("layers diamond", compute_layers(["a", "b", "c", "d"], {"d": ["b", "c"], "b": ["a"], "c": ["a"]}, [])["d"], 2)
    w = []
    lay = compute_layers(["a", "b"], {"a": ["b"], "b": ["a"]}, w)
    eq("layers cycle terminates", sorted(lay), ["a", "b"])
    eq("layers cycle warns", [x["code"] for x in w], ["DEP_CYCLE"])
    eq("reaches", (reaches({"a": ["b"], "b": ["c"]}, "a", "c"), reaches({"a": ["b"]}, "b", "a")), (True, False))

    # build_plan(): union-find by write-set overlap within a layer
    m = {"head": "", "files": {f: _map_file("python") for f in ("x.py", "y.py", "z.py", "w.py")},
         "wus": [_map_wu("W1", "apply", {"x.py": 2}), _map_wu("W2", "apply", {"x.py": 1, "y.py": 1}),
                 _map_wu("W3", "apply", {"z.py": 1}), _map_wu("W4", "apply", {"w.py": 1}, depends_on=["W1"]),
                 _map_wu("W5", "apply", {"z.py": 1, "w.py": 1}, readonly=True)]}
    plan = build_plan(m, dict(P))
    eq("plan clusters by overlap", sorted(c["wus"] for c in plan["clusters"]), [["W1", "W2"], ["W3"], ["W4"], ["W5"]])
    lay_of = {tuple(c["wus"]): c["layer"] for c in plan["clusters"]}
    eq("plan layers", (lay_of[("W1", "W2")], lay_of[("W3",)], lay_of[("W4",)]), (0, 0, 1))
    eq("plan readonly WU is not merged", [c["readonly"] for c in plan["clusters"] if c["wus"] == ["W5"]], [True])
    eq("plan siblings", sorted(c["siblings"] for c in plan["clusters"] if c["layer"] == 0),
       [["C1", "C2"], ["C1", "C3"], ["C2", "C3"]])
    m2 = dict(m, wus=[_map_wu("W1", "apply", {"x.py": 1}), _map_wu("W2", "apply", {"x.py": 1}, depends_on=["W1"])])
    plan2 = build_plan(m2, dict(P))
    eq("plan dependent WUs stay apart", sorted(c["wus"] for c in plan2["clusters"]), [["W1"], ["W2"]])
    # the single-agent aggregate costs docs as docs (same hops as the one cluster holding the file)
    md = {"head": "", "files": {"r.md": _map_file("docs")}, "wus": [_map_wu("W1", "apply", {"r.md": 8})]}
    pd = build_plan(md, dict(P))
    eq("plan single-agent docs lang", (pd["single_agent_est"]["hops"], pd["clusters"][0]["est_hops"]), (16, 16))

    # params provenance line
    eq("source defaults", params_source_text({"calibration": None, "flags": []}), "defaults")
    eq("source none", params_source_text(None), "defaults")
    eq("source flags", params_source_text({"calibration": None, "flags": ["budget"]}), "defaults+flags")
    eq("source calibration", params_source_text({"calibration": "c.json", "n": 12, "date": "2026-10-06", "flags": []}),
       "calibration.json (n=12, 2026-10-06)")
    eq("source calibration+flags", params_source_text({"calibration": "c.json", "n": 12, "date": "2026-10-06", "flags": ["budget"]}),
       "calibration.json (n=12, 2026-10-06)+flags")
    hdr = render(dict(plan2, params=dict(P, source={"calibration": "c.json", "n": 12, "date": "2026-10-06", "flags": []})), [])
    eq("render header shows provenance", "params: calibration.json (n=12, 2026-10-06)" in hdr.split("\n")[0], True)

    # calibrate: refuses below CALIB_MIN_ROWS, records provenance otherwise
    def calib_case(nrows):
        with tempfile.TemporaryDirectory() as d:
            clusters = [{"id": "C%d" % i, "wus": ["W%d" % i], "commit_tag": "[W%d]" % i, "est_tokens": 60000,
                         "est_hops": 20, "est_output": 0} for i in range(1, nrows + 1)]
            agents = [{"description": "[W%d] x" % i, "peak_context": 40000 + 1000 * (4 + i), "tool_calls": 4 + i,
                       "file": "/x/projects/p/sess-1/subagents/agent-%d.jsonl" % i} for i in range(1, nrows + 1)]
            paths = {}
            for name, obj in (("bench", {"agents": agents}), ("plan", {"clusters": clusters})):
                paths[name] = os.path.join(d, name + ".json")
                write_json(paths[name], obj)
            out = os.path.join(d, "calibration.json")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_calibrate(argparse.Namespace(bench=[paths["bench"]], plan=[paths["plan"]], out=out))
            return (read_json(out, "calibration") if os.path.isfile(out) else None), buf.getvalue(), \
                (load_calibration(out) if os.path.isfile(out) else None)

    got, text, _ = calib_case(CALIB_MIN_ROWS - 1)
    eq("calibrate refuses below the minimum rows", (got, "nothing changed" in text), (None, True))
    got, text, loaded = calib_case(CALIB_MIN_ROWS)
    eq("calibrate records provenance", (got["n_rows"], got["sessions"], got["date"] == time.strftime("%Y-%m-%d"),
                                        got["rmse"], got["mean_abs_pct"], got["overhead"], got["hop_tokens"]),
       (CALIB_MIN_ROWS, ["sess-1"], True, 0, 0.0, 40000, 1000))
    eq("load_calibration returns constants + provenance", loaded,
       ({"overhead": 40000, "hop_tokens": 1000}, {"n": CALIB_MIN_ROWS, "date": time.strftime("%Y-%m-%d")}))

    # calibrate with several --bench / --plan files: pooled guard, unjoined report, per-file provenance
    def mk_clusters(ids):
        return [{"id": "C%d" % i, "wus": ["W%d" % i], "commit_tag": "[W%d]" % i, "est_tokens": 60000,
                 "est_hops": 20, "est_output": 0} for i in ids]

    def mk_agents(ids, base=40000, sess="s", **kw):
        return [dict({"description": "[W%d] x" % i, "peak_context": base + 1000 * (4 + i), "tool_calls": 4 + i,
                      "file": "/x/projects/p/%s/subagents/agent-%d.jsonl" % (sess, i)}, **kw) for i in ids]

    def multi_case(benches, plans, argv_style="ns"):
        with tempfile.TemporaryDirectory() as d:
            bp, pp = [], []
            for i, o in enumerate(benches):
                bp.append(os.path.join(d, "bench%d.json" % i))
                write_json(bp[-1], {"agents": o})
            for i, o in enumerate(plans):
                pp.append(os.path.join(d, "plan%d.json" % i))
                write_json(pp[-1], {"clusters": o})
            out = os.path.join(d, "calibration.json")
            buf, err = io.StringIO(), io.StringIO()
            code = 0
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                try:
                    if argv_style == "flags":  # repeated flags through the real parser
                        argv = ["calibrate", "--out", out]
                        for x in bp:
                            argv += ["--bench", x]
                        for x in pp:
                            argv += ["--plan", x]
                        main(argv)
                    else:
                        cmd_calibrate(argparse.Namespace(bench=bp, plan=pp, out=out))
                except SystemExit as e:
                    code = e.code
            return (read_json(out, "calibration") if os.path.isfile(out) else None), buf.getvalue(), code

    # two bench + two plan files with colliding cluster ids C1..C6: 12 rows, nothing deduped across files
    got, text, _ = multi_case([mk_agents(range(1, 7), sess="sa"), mk_agents(range(1, 7), base=41000, sess="sb")],
                              [mk_clusters(range(1, 7)), mk_clusters(range(1, 7))])
    eq("calibrate pools two bench+plan pairs", (got["n_rows"], got["sessions"], len(set(r["source"] for r in got["data"]))),
       (12, ["sa", "sb"], 2))
    eq("calibrate sources keep colliding cluster ids apart", sorted(r["source"] for r in got["data"] if r["cluster"] == "C1"),
       ["bench0.json#1", "bench1.json#2"])
    # repeated flags go through the real parser
    got, _, _ = multi_case([mk_agents(range(1, 7), sess="sa"), mk_agents(range(1, 7), base=41000, sess="sb")],
                           [mk_clusters(range(1, 7)), mk_clusters(range(1, 7))], "flags")
    eq("calibrate repeated --bench/--plan flags", got and got["n_rows"], 12)
    # one plan for two benches, each bench covering half of it: pooled to the minimum, nothing unjoined
    got, text, _ = multi_case([mk_agents(range(1, 6), sess="sa"), mk_agents(range(6, 11), sess="sb")],
                              [mk_clusters(range(1, 11))])
    eq("calibrate one plan for two benches", (got["n_rows"], "unjoined" in text), (CALIB_MIN_ROWS, False))
    # the same spawn present in two bench files counts once; 9 distinct rows stay below the guard
    got, text, _ = multi_case([mk_agents(range(1, 10)), mk_agents(range(1, 10))], [mk_clusters(range(1, 10))])
    eq("calibrate drops duplicate spawns", (got, "dropped 9 duplicate" in text, "nothing changed" in text), (None, True, True))
    # two distinct runs with equal numbers are both kept; the same agent id in two bench files counts once
    twin = [dict(x, file="/x/projects/p/s/subagents/agent-t%d.jsonl" % i) for i, x in enumerate(mk_agents(range(1, 11), base=40000))]
    twin2 = [dict(x, peak_context=x["peak_context"], file="/x/projects/p/s2/subagents/agent-u%d.jsonl" % i) for i, x in enumerate(twin)]
    got, text, _ = multi_case([twin, twin2], [mk_clusters(range(1, 11))])
    eq("calibrate keeps distinct runs with equal numbers", (got["n_rows"], "duplicate" in text), (20, False))
    ided = [dict(x, agent_id="id%d" % i, file="/y/%d/a.jsonl" % i) for i, x in enumerate(mk_agents(range(1, 10)))]
    got, text, _ = multi_case([ided, [dict(x) for x in ided]], [mk_clusters(range(1, 10))])
    eq("calibrate drops the same agent id in two benches", (got, "dropped 9 duplicate" in text, "no agent identity" in text), (None, True, False))
    bare = [{k: v for k, v in x.items() if k != "file"} for x in mk_agents(range(1, 10))]
    got, text, _ = multi_case([bare, [dict(x) for x in bare]], [mk_clusters(range(1, 10))])
    eq("calibrate falls back to tag/peak/calls without identity", (got, "9 had no agent identity" in text), (None, True))
    # plan/bench count mismatch is refused
    got, text, code = multi_case([mk_agents([1]), mk_agents([2]), mk_agents([3])], [mk_clusters([1]), mk_clusters([2])])
    eq("calibrate refuses 3 benches for 2 plans", (got, code), (None, 2))
    # unjoined report: every plan piece without a row says why, and unknown tags are listed
    agents = mk_agents(range(1, 10)) + mk_agents([10], peak_context=0) + mk_agents([11], type="main")         + [{"description": "[W99] stray", "peak_context": 50000, "tool_calls": 5}, {"description": "untagged", "peak_context": 1, "tool_calls": 1}]
    got, text, _ = multi_case([agents], [mk_clusters(range(1, 13))])
    eq("calibrate reports unjoined pieces with reasons",
       (got, [l for l in text.splitlines() if l.startswith("  unjoined")]),
       (None, ["  unjoined: C10 [W10]: " + MISS_TEXT[MISS_EMPTY], "  unjoined: C11 [W11]: " + MISS_TEXT[MISS_MAIN],
               "  unjoined: C12 [W12]: " + MISS_TEXT[MISS_NONE]]))
    eq("calibrate reports unmatched agents", [l for l in text.splitlines() if l.startswith("  unmatched")],
       ["  unmatched agent in bench0.json: tag W99", "  unmatched agent in bench0.json: no [tag] in description: untagged"])

    # ere_compatible(): Python-only syntax must not reach `git grep -E`
    for pat, want in (
        ("foo", True), ("foo_bar\\.baz", True), ("a|b", True), ("foo(bar)+", True),
        ("[a-z]+x", True), ("[]a]x", True), ("a[(?]b", True), ("\\(\\?", True), ("\\\\d", True),
        ("^\\s*x", False), ("[\\d]", False), ("\\d+", False), ("\\w+", False), ("\\bfoo\\b", False),
        ("(?:a|b)", False), ("(?<=x)y", False), ("(?i)x", False), ("a.*?b", False), ("a+?", False),
        ("a{2}?", False), ("a*+", False), ("(a)\\1", False), ("x\\", False),
    ):
        eq("ere_compatible %r" % pat, ere_compatible(pat), want)

    with tempfile.TemporaryDirectory() as d:
        # Repo.grep() without git: Python scan for every pattern, bad regexes skipped
        with open(os.path.join(d, "f.txt"), "w", encoding="utf-8") as f:
            f.write("alpha 12\nbeta\nalpha x\n")
        repo = Repo(d, False)
        eq("grep python-only pattern", [(p, n) for p, n, _ in repo.grep([r"alpha \d+"])], [("f.txt", 1)])
        eq("grep plain pattern", [n for _, n, _ in repo.grep(["alpha"])], [1, 3])
        eq("grep bad pattern skipped", repo.grep(["(unclosed"]), [])

        # load_graph(): silent when absent; warns on stderr and returns None when unusable
        gdir = os.path.join(d, "graphify-out")
        os.makedirs(gdir)
        eq("graph absent", quiet(load_graph, d, ""), (None, ""))
        gp = os.path.join(gdir, "graph.json")
        for label, text in (("not json", "{nope"), ("list root", "[1, 2]"), ("bad nodes", '{"nodes": 5}')):
            with open(gp, "w", encoding="utf-8") as f:
                f.write(text)
            r, err = quiet(load_graph, d, "")
            eq("graph %s -> None" % label, r, None)
            eq("graph %s warns" % label, err.startswith("partition: ignoring unusable graph"), True)
        with open(gp, "w", encoding="utf-8") as f:
            f.write('{"nodes": [{"id": "n1", "source_file": "a.py", "community": 1},'
                    ' {"id": "n2", "source_file": "b.py", "community": 2}],'
                    ' "links": [{"source": "n1", "target": "n2"}]}')
        r, err = quiet(load_graph, d, "")
        eq("graph ok", ((r or {}).get("community"), (r or {}).get("coupling"), err),
           ({"a.py": 1, "b.py": 2}, [["a.py", "b.py", 1.0]], ""))

    # ---- isolation: additive touches, layering, plan fields (pure planning, no git)
    def iso_map(wus, names):
        return {"head": "h" * 40, "files": {n: _map_file("docs" if n.endswith(".md") else "python") for n in names},
                "wus": wus}

    # ---- deliverables: opt-in review units (pure planning, no git)
    def dmap(*names):
        paths = ("ui/a.py", "ui/b.py", "db/c.py")
        m = iso_map([_map_wu("W%d" % (i + 1), "apply", {f: 1}) for i, f in enumerate(paths)], paths)
        for wu, name in zip(m["wus"], names):
            if name:
                wu["delivers"] = name
        return m

    def dsum(plan):
        return [(d["name"], d["tags"], d["base"]) for d in plan["deliverables"]]

    pd = build_plan(dmap(), dict(P, run="t"))
    eq("deliverables are off by default", ("deliverables" in pd, "deliverables" in render(pd, pd["warnings"]),
                                           [w for w in pd["warnings"] if "DELIVERABLE" in w["code"]]), (False, False, []))
    pd = build_plan(dmap("api", "api", "store"), dict(P, run="t"))
    base0 = pd["base_sha"] or "main"
    slug0 = _slug((pd["base_sha"] or "")[:8] or "run")
    eq("declared deliverables group and stack", dsum(pd),
       [("api", ["W1", "W2"], base0), ("store", ["W3"], "dk/%s/api" % slug0)])
    pd = build_plan(dmap(), dict(P, deliverables=True))
    eq("--deliverables splits by directory", ([(d["name"], d["tags"]) for d in pd["deliverables"]],
                                              [w["code"] for w in pd["warnings"] if "DELIVERABLE" in w["code"]]),
       ([("db", ["W3"]), ("ui", ["W1", "W2"])], ["AUTO_DELIVERABLES"]))
    same = iso_map([_map_wu("W1", "apply", {"a.py": 1}), _map_wu("W2", "apply", {"a.py": 1})], ("a.py",))
    same["wus"][0]["delivers"], same["wus"][1]["delivers"] = "x", "b"
    pd = build_plan(same, dict(P))
    eq("one cluster, two names: sorted-first wins and is reported",
       ([d["name"] for d in pd["deliverables"]], [w["code"] for w in pd["warnings"] if "DELIVERABLE" in w["code"]]),
       (["b"], ["DELIVERABLE_CONFLICT"]))

    names = ("x.py", "y.py", "doc.md", "reg.txt", "c.json", "d.json")
    mi = iso_map([_map_wu("W1", "apply", {"x.py": 1, "doc.md": 1}), _map_wu("W2", "apply", {"y.py": 1, "doc.md": 1})], names)
    pw = build_plan(mi, dict(P, isolation="worktree", run="t"))
    ps = build_plan(mi, dict(P))
    eq("iso worktree: *.md overlap keeps clusters apart in one layer",
       ([c["wus"] for c in pw["clusters"]], pw["layers"]), ([["W1"], ["W2"]], [["C1", "C2"]]))
    eq("iso shared: *.md overlap merges as before", [c["wus"] for c in ps["clusters"]], [["W1", "W2"]])
    eq("iso worktree: md touch is additive, code exclusive",
       {f["path"]: f["mode"] for f in pw["clusters"][0]["files"]}, {"x.py": "exclusive", "doc.md": "additive"})
    eq("iso worktree: no PARALLEL_OVERLAP for additive-only overlap",
       [w["code"] for w in pw["warnings"] if w["code"] == "PARALLEL_OVERLAP"], [])
    eq("iso shared: overlap warning only when clusters really share a layer", ps["layers"], [["C1"]])
    eq("iso shared plan carries no worktree fields",
       (ps["isolation"], "join" in ps, any("branch" in c for c in ps["clusters"]), ps["clusters"][0]["isolation"]),
       ("shared", False, False, "shared"))
    eq("iso worktree: branches + join order",
       ([c["branch"] for c in pw["clusters"]], pw["join"]), (["dk/t/W1", "dk/t/W2"], {"branch": "dk/t/integration", "order": ["C1", "C2"]}))
    eq("iso render marks worktree mode only", (" | isolation: worktree (run t)" in render(pw, []).split("\n")[0],
                                                "isolation:" in render(ps, []).split("\n")[0]), (True, False))
    both = iso_map([_map_wu("W1", "apply", {"x.py": 1}), _map_wu("W2", "apply", {"x.py": 1, "y.py": 1})], names)
    eq("iso worktree: exclusive code overlap still merges",
       [c["wus"] for c in build_plan(both, dict(P, isolation="worktree"))["clusters"]], [["W1", "W2"]])
    eq("iso worktree: --additive glob covers code-like files",
       len(build_plan(iso_map([_map_wu("W1", "apply", {"c.json": 1}), _map_wu("W2", "apply", {"c.json": 1})], names),
                      dict(P, isolation="worktree", additive=["*.json"]))["clusters"]), 2)
    eq("iso worktree: without it the config file is exclusive",
       len(build_plan(iso_map([_map_wu("W1", "apply", {"c.json": 1}), _map_wu("W2", "apply", {"c.json": 1})], names),
                      dict(P, isolation="worktree"))["clusters"]), 1)
    eq("iso worktree: seeds.additive from both WUs",
       len(build_plan(iso_map([_map_wu("W1", "apply", {"reg.txt": 1}, additive=["reg.txt"]),
                               _map_wu("W2", "apply", {"reg.txt": 1}, additive=["reg.txt"])], names),
                      dict(P, isolation="worktree"))["clusters"]), 2)
    eq("iso worktree: declared by one WU only is still exclusive",
       len(build_plan(iso_map([_map_wu("W1", "apply", {"reg.txt": 1}, additive=["reg.txt"]),
                               _map_wu("W2", "apply", {"reg.txt": 1})], names),
                      dict(P, isolation="worktree"))["clusters"]), 1)
    eq("is_additive_path", [is_additive_path(x, ["reg.txt", "gen/*.json", "dir"]) for x in
                            ("a/B.MD", "x.py", "reg.txt", "gen/a.json", "gen/sub/a.json", "dir/f.py")],
       [True, False, True, True, False, True])
    with tempfile.TemporaryDirectory() as d:
        # seeds.additive both seeds the WU and is recorded in the map
        with open(os.path.join(d, "reg.txt"), "w", encoding="utf-8") as f:
            f.write("x\n")
        wf = os.path.join(d, "wus.json")
        write_json(wf, [{"id": "W1", "seeds": {"additive": ["reg.txt", "new/*.md"]}}])
        loaded = load_wus(wf)
        hits, _, planned = build_wu_hits(Repo(d, False), loaded[0], [])
        eq("seeds.additive seeds like paths/globs", (loaded[0]["seeds"]["additive"], sorted(hits), planned),
           (["reg.txt", "new/*.md"], ["reg.txt"], ["new/*.md"]))
        write_json(wf, [{"id": "W1", "seeds": {"paths": ["reg.txt"]}}])
        eq("map shape unchanged without seeds.additive", "additive" in load_wus(wf)[0]["seeds"], False)
        # CLI: --isolation / --additive / --run reach the plan; the default stays shared
        mp = os.path.join(d, "m.json")
        write_json(mp, mi)
        for extra, want in (([], ("shared", None)), (["--isolation", "worktree", "--additive", "*.json", "--additive", "g/*", "--run", "r1"],
                                                      ("worktree", ["*.json", "g/*"]))):
            out = os.path.join(d, "p.json")
            with contextlib.redirect_stdout(io.StringIO()):
                main(["plan", "--map", mp, "--out", out, "--no-calibration"] + extra)
            pl = read_json(out, "plan")
            eq("cli plan %s" % (extra[:2],), (pl["isolation"], pl.get("additive_globs")), want)
        eq("cli plan --run", pl["join"]["branch"], "dk/r1/integration")
        eq("cli plan rejects --isolation bogus", quiet(main, ["plan", "--map", mp, "--isolation", "bogus"])[0], ("exit", 2))
        # show prints the branch (and the worktree once `worktrees` recorded it)
        write_json(out, pl)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_show(argparse.Namespace(cluster="C1", plan=out))
        eq("show: branch before worktrees", "worktree: (not created yet" in buf.getvalue() and "branch dk/r1/W1" in buf.getvalue(), True)
        pl["clusters"][0]["worktree"] = "/w/C1"
        write_json(out, pl)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_show(argparse.Namespace(cluster="C1", plan=out))
        eq("show: worktree path + branch", "worktree: /w/C1 | branch dk/r1/W1" in buf.getvalue(), True)
        eq("worktrees refuses a shared-mode plan",
           quiet(cmd_worktrees, argparse.Namespace(plan=mp, layer=0, root=d, repo=d))[0], ("exit", 2))

    # ---- worktrees + join in temporary git repos
    if shutil.which("git") is None:
        print("partition selftest: git not found, worktree/join cases skipped")
    else:
        def git(cwd, *args):
            rc, out, err = git_run(list(args), cwd)
            if rc != 0:
                raise RuntimeError("git %s failed in %s: %s" % (" ".join(args), cwd, err.strip()))
            return out.strip()

        def put(cwd, name, text, append=False):
            p = os.path.join(cwd, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a" if append else "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

        def commit(cwd, msg, *paths):
            git(cwd, "add", "--", *paths)
            git(cwd, "commit", "-q", "-m", msg, "--", *paths)

        def new_repo(base, files):
            os.makedirs(base)
            git(base, "init", "-q")
            for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false"),
                         ("core.autocrlf", "false"), ("core.safecrlf", "false")):
                git(base, "config", k, v)
            for n, t in files.items():
                put(base, n, t)
            commit(base, "init", *files)
            return git(base, "rev-parse", "HEAD")

        def run_cmd(fn, **kw):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                try:
                    rc = fn(argparse.Namespace(**kw))
                except SystemExit as e:
                    rc = ("exit", e.code)
            return rc, buf.getvalue()

        base_files = {"README.md": "# Doc\n", "registry.txt": "base\n", "a.py": "a\n", "b.py": "b\n", "c.py": "c\n"}
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)  # git reports resolved paths; macOS's temp dir is behind a symlink
            integ = os.path.join(d, "int")
            head = new_repo(integ, base_files)
            wts = os.path.join(d, "wt")
            mg = iso_map([_map_wu("W1", "apply", {"a.py": 1, "README.md": 1, "registry.txt": 1}, additive=["registry.txt"]),
                          _map_wu("W2", "apply", {"b.py": 1, "README.md": 1, "registry.txt": 1}, additive=["registry.txt"]),
                          _map_wu("W3", "apply", {"c.py": 1}, depends_on=["W1"])],
                         tuple(base_files))
            mg["head"] = head
            plan = build_plan(mg, dict(P, isolation="worktree", run="t"))
            pf = os.path.join(d, "plan.json")
            write_json(pf, plan)
            eq("join fixture layers", plan["layers"], [["C1", "C2"], ["C3"]])
            eq("join fixture: registry and README are additive for both",
               {f["path"]: f["mode"] for f in plan["clusters"][0]["files"]},
               {"a.py": "exclusive", "README.md": "additive", "registry.txt": "additive"})
            rc, out = run_cmd(cmd_worktrees, plan=pf, layer=0, root=wts, repo=integ)
            eq("worktrees layer 0: rc + created", (rc, out.count("(created)")), (0, 2))
            c1, c2 = os.path.join(wts, "C1"), os.path.join(wts, "C2")
            eq("worktrees layer 0 branch from base_sha",
               (git(c1, "rev-parse", "HEAD"), git(c2, "rev-parse", "HEAD"), git(c1, "symbolic-ref", "--short", "HEAD")),
               (head, head, "dk/t/W1"))
            rc, out = run_cmd(cmd_worktrees, plan=pf, layer=0, root=wts, repo=integ)
            eq("worktrees is idempotent", (rc, out.count("(exists)"), len(worktree_list(integ))), (0, 2, 3))
            eq("worktrees records the paths in the plan",
               [c.get("worktree") for c in read_json(pf, "plan")["clusters"][:2]], [posix(c1), posix(c2)])
            eq("worktrees refuses a layer out of range", run_cmd(cmd_worktrees, plan=pf, layer=9, root=wts, repo=integ)[0], ("exit", 2))
            # both clusters append to the same Markdown file and to the WU-declared registry
            put(c1, "README.md", "from w1\n", append=True)
            put(c1, "registry.txt", "reg w1\n", append=True)
            put(c1, "a.py", "a1\n", append=True)
            commit(c1, "[W1] first", "README.md", "registry.txt", "a.py")
            put(c2, "README.md", "from w2\n", append=True)
            put(c2, "registry.txt", "reg w2\n", append=True)
            commit(c2, "[W2] first", "README.md", "registry.txt")
            put(c2, "b.py", "b2\n", append=True)
            commit(c2, "[W2] second", "b.py")
            before = git(integ, "rev-parse", "HEAD")
            eq("join: a cluster branch is refused as the integration worktree",
               run_cmd(cmd_join, plan=pf, layer=0, repo=c1, remove_worktrees=False)[0], ("exit", 2))
            rc, out = run_cmd(cmd_join, plan=pf, layer=0, repo=integ, remove_worktrees=True)
            eq("join: additive overlap unions cleanly", (rc, "unioned" in out), (0, True))
            with open(os.path.join(integ, "README.md"), encoding="utf-8") as f:
                readme = f.read()
            with open(os.path.join(integ, "registry.txt"), encoding="utf-8") as f:
                reg = f.read()
            eq("join: union keeps base + both appends",
               (readme.split(), reg.split(), "<<<<" in readme + reg or ">>>>" in readme + reg),
               (["#", "Doc", "from", "w1", "from", "w2"], ["base", "reg", "w1", "reg", "w2"], False))
            eq("join: linear history, no merge commits, tags kept",
               (git(integ, "rev-list", "--merges", "--count", before + "..HEAD"),
                git(integ, "log", "--reverse", "--format=%s", before + "..HEAD").split("\n")),
               ("0", ["[W1] first", "[W2] first", "[W2] second"]))
            eq("join: clean tree, no pick left behind",
               (git(integ, "status", "--porcelain", "--untracked-files=no"),
                git_run(["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"], integ)[0] != 0), ("", True))
            eq("join --remove-worktrees", (os.path.exists(c1), os.path.exists(c2), len(worktree_list(integ))), (False, False, 1))
            after = git(integ, "rev-parse", "HEAD")
            rc, out = run_cmd(cmd_join, plan=pf, layer=0, repo=integ, remove_worktrees=False)
            eq("join is re-runnable (nothing new)", (rc, git(integ, "rev-parse", "HEAD") == after, "nothing new" in out), (0, True, True))
            # tags still attribute after the join; additive collisions are not reported in worktree mode
            eq("check --after after a join", check_after(plan, head, integ), ([], 3, 3))
            eq("check --after in shared mode would flag the shared README",
               [w["code"] for w in check_after(dict(plan, isolation="shared"), head, integ)[0]], ["COLLISION"])
            # layer 1 branches from the integration tip
            rc, out = run_cmd(cmd_worktrees, plan=pf, layer=1, root=wts, repo=integ)
            c3 = os.path.join(wts, "C3")
            eq("worktrees layer 1 branches from the integration tip", (rc, git(c3, "rev-parse", "HEAD") == after), (0, True))
            put(c3, "c.py", "c3\n", append=True)
            commit(c3, "[W3] c", "c.py")
            rc, out = run_cmd(cmd_join, plan=pf, layer=1, repo=integ, remove_worktrees=False)
            eq("join layer 1", (rc, git(integ, "log", "--reverse", "--format=%s", head + "..HEAD").split("\n")),
               (0, ["[W1] first", "[W2] first", "[W2] second", "[W3] c"]))
            eq("check --after for the whole run", check_after(plan, head, integ), ([], 4, 4))
            plan["auto_deliverables"] = True
            compute_warnings(plan)
            stats = {}
            eq("check --after with stats collection", check_after(plan, head, integ, stats=stats), ([], 4, 4))
            eq("deliverable roll-up attributes commits per deliverable",
               deliverable_rollup(plan, stats),
               "deliverables (attribution roll-up):\n  D1 main [W1,W2,W3] -> dk/t/main: 4 commit(s), clean")
            put(integ, "a.py", "loose\n", append=True)
            commit(integ, "no tag here", "a.py")
            stats = {}
            aw = check_after(plan, head, integ, stats=stats)[0]
            eq("untagged commit surfaces in the roll-up's unattributable line",
               ([w["code"] for w in aw], "unattributable: 1 commit(s)" in deliverable_rollup(plan, stats)),
               (["UNTAGGED"], True))

        with tempfile.TemporaryDirectory() as d:
            integ = os.path.join(d, "int")
            head = new_repo(integ, dict(base_files, **{"shared.txt": "one\ntwo\nthree\n"}))
            mx = iso_map([_map_wu("W1", "apply", {"a.py": 1}), _map_wu("W2", "apply", {"b.py": 1})], tuple(base_files))
            mx["head"] = head
            plan = build_plan(mx, dict(P, isolation="worktree", run="x"))
            pf = os.path.join(d, "plan.json")
            write_json(pf, plan)
            run_cmd(cmd_worktrees, plan=pf, layer=0, root=os.path.join(d, "wt"), repo=integ)
            c1, c2 = os.path.join(d, "wt", "C1"), os.path.join(d, "wt", "C2")
            put(c1, "shared.txt", "ONE\ntwo\nthree\n")
            put(c1, "README.md", "w1\n", append=True)
            commit(c1, "[W1] edit shared", "shared.txt", "README.md")
            put(c2, "b.py", "b2\n", append=True)
            commit(c2, "[W2] b", "b.py")
            put(c2, "shared.txt", "uno\ntwo\nthree\n")
            put(c2, "README.md", "w2\n", append=True)
            commit(c2, "[W2] edit shared", "shared.txt", "README.md")
            rc, out = run_cmd(cmd_join, plan=pf, layer=0, repo=integ, remove_worktrees=True)
            tip = git(integ, "rev-parse", "HEAD")
            eq("join: exclusive conflict hands back (exit 1, names cluster + file)",
               (rc, "cluster C2" in out, "shared.txt" in out, "README.md" in out.split("non-additive")[1]), (1, True, True, False))
            eq("join: conflict leaves the integration branch clean and the cluster unjoined",
               (git(integ, "status", "--porcelain", "--untracked-files=no"),
                git_run(["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"], integ)[0] != 0,
                git(integ, "log", "--format=%s", head + "..HEAD").split("\n"),
                git(integ, "show", "HEAD:b.py")), ("", True, ["[W1] edit shared"], "b"))
            eq("join: nothing removed after a failed join", os.path.isdir(c2), True)
            eq("join: tip is exactly the cluster before the conflict", git(integ, "rev-parse", "HEAD"), tip)

    bad = 0
    for label, got, want in cases:
        if got != want:
            bad += 1
            print("FAIL %s: got %r, want %r" % (label, got, want))
    print("partition selftest: %d cases, %d failed" % (len(cases), bad))
    return 1 if bad else 0


def main(argv=None):
    if "--selftest" in (sys.argv[1:] if argv is None else argv):
        return selftest()
    ap = argparse.ArgumentParser(prog="partition.py", description="Advisory work partitioner for subagent planning.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("map", help="grep seeds, collect per-file numbers, importers, tests")
    add_map_args(p)
    p.add_argument("--out", default="partition.map.json")
    p.set_defaults(fn=cmd_map)
    p = sub.add_parser("plan", help="layer, cluster by write-set overlap, estimate")
    p.add_argument("--map", required=True)
    p.add_argument("--out", default="partition.json")
    add_plan_args(p)
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("check", help="warnings for a plan (hand-edits OK); --after audits commits")
    p.add_argument("--plan", required=True)
    p.add_argument("--after", action="store_true", help="audit commits in base..HEAD by [Wn] tag")
    p.add_argument("--base", default="", help="base sha for --after (default: plan base_sha)")
    p.add_argument("--write", action="store_true", help="store recomputed estimates/warnings back into the plan")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("calibrate", help="refit overhead/hop_tokens from `bench --json` output joined to plan(s)")
    p.add_argument("--bench", nargs="+", action="extend", required=True,
                   help="bench.json file(s) from `bench PATH --json` (repeatable)")
    p.add_argument("--plan", nargs="+", action="extend", required=True,
                   help="partition.json file(s), repeatable (one for all benches, or one per bench)")
    p.add_argument("--out", default="", help="default: <config>/delegate-kit/calibration.json")
    p.set_defaults(fn=cmd_calibrate)
    p = sub.add_parser("show", help="compact view of one cluster (what a subagent reads)")
    p.add_argument("cluster")
    p.add_argument("--plan", required=True)
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("worktrees", help="create (idempotently) one worktree + branch per cluster of a layer")
    p.add_argument("--plan", required=True)
    p.add_argument("--layer", type=int, required=True)
    p.add_argument("--root", required=True, help="directory that will hold one worktree per cluster (<root>/<Cn>)")
    p.add_argument("--repo", default=".", help="integration worktree (default .); layers > 0 branch from its HEAD")
    p.set_defaults(fn=cmd_worktrees)
    p = sub.add_parser("join", help="cherry-pick a layer's cluster branches into the integration worktree (run there)")
    p.add_argument("--plan", required=True)
    p.add_argument("--layer", type=int, required=True)
    p.add_argument("--repo", default=".", help="integration worktree (default .)")
    p.add_argument("--remove-worktrees", action="store_true", dest="remove_worktrees",
                   help="after a successful join, `git worktree remove` the layer's cluster worktrees")
    p.set_defaults(fn=cmd_join)
    p = sub.add_parser("auto", help="map + plan + check; writes partition.map.json and partition.json")
    add_map_args(p)
    add_plan_args(p)
    p.add_argument("--out-dir", default="", dest="out_dir", help="default: <repo>/.delegate-kit/partition")
    p.set_defaults(fn=cmd_auto)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        rc = a.fn(a)
    except KeyboardInterrupt:
        return 130
    return rc if isinstance(rc, int) else 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
