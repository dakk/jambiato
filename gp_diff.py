#!/usr/bin/env python3
# Copyright 2024-2026 Davide Gessa

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

# http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Generate a side-by-side HTML diff of two Gray Paper versions.

Equation/formula numbering is computed with jambiato (jambiato.py in this
directory), the same extractor used for the paper metadata DB, so numbers
match the published PDF (per-section equation counters).

Usage:
    python3 gp_diff.py --tag0 v0.8.0 --tag1 v0.8.1 \
        --out gp-0.8.0-vs-0.8.1.html

The Gray Paper LaTeX sources are read from a local clone of
https://github.com/gavofyork/graypaper. By default the script looks for it
at ../graypaper (sibling of this repo); override with --repo or the
GP_REPO environment variable. If the clone is missing, it is fetched
automatically.

Requires: TexSoup (pip install TexSoup). Network access is needed once to
clone the graypaper repo (if absent) and in the browser (MathJax CDN) to
render the formulas.
"""

import argparse
import difflib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import types

try:
    import requests  # noqa: F401
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jambiato  # noqa: E402
from TexSoup import TexSoup  # noqa: E402

def _default_repo() -> str:
    """Locate the graypaper clone: $GP_REPO, then ../graypaper, then
    ~/Repositories/graypaper. Returns the path (may not exist yet)."""
    env = os.environ.get("GP_REPO")
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (
        os.path.join(os.path.dirname(here), "graypaper"),
        os.path.expanduser("~/Repositories/graypaper"),
    ):
        if os.path.isdir(os.path.join(cand, ".git")):
            return cand
    return os.path.join(os.path.dirname(here), "graypaper")


GRAYPAPER_URL = "https://github.com/gavofyork/graypaper.git"
REPO = _default_repo()

ENV_CONVERT = [
    (r"\begin{align}", r"\begin{aligned}"),
    (r"\end{align}", r"\end{aligned}"),
    (r"\begin{align*}", r"\begin{aligned}"),
    (r"\end{align*}", r"\end{aligned}"),
    (r"\begin{gather}", r"\begin{gathered}"),
    (r"\end{gather}", r"\end{gathered}"),
    (r"\begin{gather*}", r"\begin{gathered}"),
    (r"\end{gather*}", r"\end{gathered}"),
    (r"\begin{multline}", r"\begin{gathered}"),
    (r"\end{multline}", r"\end{gathered}"),
    (r"\begin{split}", r"\begin{aligned}"),
    (r"\end{split}", r"\end{aligned}"),
    (r"\begin{rcases}", r"\left.\begin{array}{l}"),
    (r"\end{rcases}", r"\end{array}\right\}"),
]


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def git_archive(tag: str, dest: str) -> None:
    subprocess.run(
        f"git -C {REPO} archive {tag} | tar -x -C {dest}",
        shell=True, check=True,
    )


def git_show(tag: str, path: str) -> str:
    r = subprocess.run(
        ["git", "-C", REPO, "show", f"{tag}:{path}"],
        capture_output=True, text=True,
    )
    return r.stdout if r.returncode == 0 else ""


def extract_equations(gp_dir: str) -> list:
    """Extract equations: numbers/labels from jambiato (matches the published
    PDF), bodies as full environments from our own parser (jambiato splits
    multi-line aligns into row fragments which do not render standalone)."""
    data = jambiato.process_tex_inputs(gp_dir, os.path.join(gp_dir, "graypaper.tex"))
    soup = TexSoup(data)
    res = jambiato.extract_sections_and_formulas(soup, True)

    rows = []          # jambiato rows: label, number, tex (may be a row fragment)
    sections = []      # (kind, label, number, title)
    cur_section, cur_title = "", ""
    for item in res:
        if item[0] == "section":
            _, _, cur_section, cur_title = item
            if cur_title and cur_title.startswith("{"):
                cur_title = cur_title.strip("{}")
        elif item[0] == "formula":
            _, label, index, tex = item
            rows.append({"label": label, "number": index, "tex": tex.strip(),
                         "section": cur_section, "section_title": cur_title or ""})

    envs = extract_envs(gp_dir)   # full environment bodies
    label2env = {lab: e for e in envs for lab in e["labels"]}

    eqs = []
    for r in rows:
        if r["label"] and r["label"] in label2env:
            e = label2env[r["label"]]
            eqs.append({"label": r["label"], "number": r["number"], "env": e["env"],
                        "body": e["body"], "section": e["section"],
                        "section_title": e["section_title"]})
        elif r["label"]:
            env = "equation"
            m = re.match(r"\\begin\{([a-z*]+)\}", r["tex"])
            if m:
                env = m.group(1)
            eqs.append({"label": r["label"], "number": r["number"], "env": env,
                        "body": r["tex"], "section": r["section"],
                        "section_title": r["section_title"]})
                        
    # unlabeled: one entry per unlabeled jambiato row, so multi-row
    # align/gather environments are split into individually numbered
    # equations exactly like in the published PDF; each row is attributed
    # to the environment that contains it. Envs that produced no jambiato
    # row at all (e.g. align*/multline*, which jambiato skips) fall back to
    # a single env-level entry.
    pool = [r for r in rows if not r["label"]]
    envs_hit = set()
    for r in pool:
        nb = norm(r["tex"])
        home = None
        if nb[:60]:
            for ei, e in enumerate(envs):
                if e["labels"]:
                    continue
                if nb[:60] in norm(e["body"]):
                    home = ei
                    break
        if home is None:
            eqs.append({"label": None, "number": r["number"], "env": "align",
                        "body": r["tex"], "section": r["section"],
                        "section_title": r["section_title"]})
        else:
            envs_hit.add(home)
            e = envs[home]
            eqs.append({"label": None, "number": r["number"], "env": e["env"],
                        "body": r["tex"], "section": e["section"],
                        "section_title": e["section_title"]})
    for ei, e in enumerate(envs):
        if e["labels"] or ei in envs_hit:
            continue
        eqs.append({"label": None, "number": "?", "env": e["env"],
                    "body": e["body"], "section": e["section"],
                    "section_title": e["section_title"]})
    return eqs


ENV_BEGIN = re.compile(r"\\begin\{(equation|align|gather|multline|eqnarray|align\*|gather\*|multline\*|equation\*)\}")
SEC_RE = re.compile(r"\\section\{([^}]*)\}")
APPX_RE = re.compile(r"\\appendix\b")
LABEL_RE = re.compile(r"\\label\{([^}]+)\}")


def extract_envs(gp_dir: str) -> list:
    """Parse the paper in \\input order, capturing whole math environments."""
    main_path = os.path.join(gp_dir, "graypaper.tex")
    with open(main_path, encoding="utf-8") as f:
        main = f.read()
    # \appendix lives in the main file; only \inputs after it are appendix
    appx_m = APPX_RE.search(main)
    appx_pos = appx_m.start() if appx_m else len(main)
    inputs = [(m.group(1), m.start())
              for m in re.finditer(r"\\input\{(text/[^}]+)\}", main)]
    order = [p for p, _ in inputs]

    def clean_title(t):
        return re.sub(r"\\[a-zA-Z]+(\[[^\]]*\])?(\{[^{}]*\})?", "", t).strip()

    envs = []
    sec_num = 0
    appx = False
    letter = 0
    cur_sec, cur_title = "", ""
    for path, pos in inputs:
        if pos > appx_pos:
            appx = True
        with open(os.path.join(gp_dir, path), encoding="utf-8") as f:
            lines = f.read().split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]
            if APPX_RE.search(line):
                appx = True
            sm = SEC_RE.search(line)
            if sm:
                if appx:
                    letter += 1
                    cur_sec = chr(64 + letter)
                else:
                    sec_num += 1
                    cur_sec = str(sec_num)
                cur_title = clean_title(sm.group(1))
            em = ENV_BEGIN.search(line)
            if em:
                env = em.group(1)
                esc_env = env.replace("*", r"\*")
                # keep the full \begin{...}...\end{...} in the body so the
                # rendered formula stays balanced after env conversion
                body_lines = [line[em.start():]]
                depth = 1
                j = i
                pair_re = re.compile(r"\\(begin|end)\{" + esc_env + r"\}")
                while j + 1 < len(lines) and depth > 0:
                    j += 1
                    body_lines.append(lines[j])
                    for m in pair_re.finditer(lines[j]):
                        depth += 1 if m.group(1) == "begin" else -1
                body = "\n".join(body_lines)
                envs.append({
                    "env": env,
                    "body": body.strip(),
                    "labels": LABEL_RE.findall(body),
                    "file": path,
                    "section": cur_sec,
                    "section_title": cur_title,
                })
                i = j
            i += 1
    return envs


def render_body(eq: dict) -> str:
    """Prepare an equation body for MathJax display."""
    b = eq["body"]
    b = re.sub(r"\\label\{[^}]*\}", "", b)
    for a, c in ENV_CONVERT:
        b = b.replace(a, c)
    for a, c in DELIM_FIX:
        b = b.replace(a, c)
    b = keep_last_group(b, "rotatebox")
    b = keep_nth_group(b, "mathchoice", 2)
    b = SIZE_CMD.sub("", b)
    b = b.replace("¬", "X")  # ¬ is a letter in GP macro names; MathJax needs [a-zA-Z]
    b = b.strip()
    # jambiato row fragments may carry a dangling \begin{...} or \end{...}
    # left over from splitting the surrounding environment; strip unmatched
    # ones so the aligned wrapper below stays balanced
    for env in set(re.findall(r"\\(?:begin|end)\{([a-z*]+)\}", b)):
        nb = len(re.findall(r"\\begin\{" + re.escape(env) + r"\}", b))
        ne = len(re.findall(r"\\end\{" + re.escape(env) + r"\}", b))
        while nb > ne:  # dangling \begin{...} at the start
            b = re.sub(r"^\\begin\{" + re.escape(env) + r"\}\s*", "", b, count=1)
            nb -= 1
        while ne > nb:  # dangling \end{...} at the end
            b = re.sub(r"\s*\\end\{" + re.escape(env) + r"\}$", "", b, count=1)
            ne -= 1
    b = b.strip()
    if not b.startswith("\\begin") and ("&" in b or "\\\\" in b):
        b = "\\begin{aligned}" + b + "\\end{aligned}"
    return b


# ---------------------------------------------------------------- macros

def read_group(s: str, i: int):
    """s[i] must be '{'; return (inner, end_index_after_close). Skips escaped chars."""
    assert s[i] == "{"
    d = 0
    k = i
    while k < len(s):
        c = s[k]
        if c == "\\":
            k += 2
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
            if d == 0:
                return s[i + 1:k], k + 1
        k += 1
    raise ValueError("unbalanced braces")


def unwrap(b: str, cmd: str) -> str:
    """Replace \\cmd{...} with its inner content (nested-safe)."""
    out, i, needle = "", 0, "\\" + cmd
    while i < len(b):
        idx = b.find(needle, i)
        if idx < 0:
            out += b[i:]
            break
        out += b[i:idx]
        j = idx + len(needle)
        while j < len(b) and b[j].isspace():
            j += 1
        if j < len(b) and b[j] == "{":
            inner, j = read_group(b, j)
            out += inner
            i = j
        else:
            out += needle
            i = j
    return out


def keep_last_group(b: str, cmd: str) -> str:
    """Replace \\cmd[opt]{..}{X} with only the last brace group X."""
    out, i, needle = "", 0, "\\" + cmd
    while i < len(b):
        idx = b.find(needle, i)
        if idx < 0:
            out += b[i:]
            break
        out += b[i:idx]
        j, last, ok = idx + len(needle), None, True
        while True:
            while j < len(b) and b[j].isspace():
                j += 1
            if j < len(b) and b[j] == "[":
                close = b.find("]", j)
                if close < 0:
                    ok = False
                    break
                j = close + 1
                continue
            if j < len(b) and b[j] == "{":
                last, j = read_group(b, j)
                continue
            break
        if ok and last is not None:
            out += last
            i = j
        else:
            out += needle
            i = idx + len(needle)
    return out


BAD_MACRO = re.compile(
    r"\\(ooalign|vcenter|offinterlineskip|hbox|drawplusplus|tikz|lwavy|lWavy|wavy|"
    r"setlength|catcode|makeatletter|makeatother|hfil|allowdisplaybreaks|includegraphics)"
)
SKIP_NAMES = {"left", "right", "theequation", "tightlist", "stacktype", "stackgap"}

SIZE_CMD = re.compile(
    r"\\(tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|"
    r"huge|Huge|smaller|Smaller|SMALLER)\b"
)


def keep_nth_group(b: str, cmd: str, n: int) -> str:
    """Replace \\cmd{G1}..{Gn}.. with only the n-th (1-based) brace group."""
    out, i, needle = "", 0, "\\" + cmd
    while i < len(b):
        idx = b.find(needle, i)
        if idx < 0:
            out += b[i:]
            break
        out += b[i:idx]
        j, groups, ok = idx + len(needle), [], True
        while True:
            while j < len(b) and b[j].isspace():
                j += 1
            if j < len(b) and b[j] == "[":
                close = b.find("]", j)
                if close < 0:
                    ok = False
                    break
                j = close + 1
                continue
            if j < len(b) and b[j] == "{":
                g, j = read_group(b, j)
                groups.append(g)
                continue
            break
        if ok and len(groups) >= n:
            out += groups[n - 1]
            i = j
        else:
            out += needle
            i = idx + len(needle)
    return out


def sanitize_macro(raw: str, name: str) -> str:
    # strip TeX comments (a trailing % would eat the newline and break the
    # re-serialized one-line definition)
    b = re.sub(r"(?<!\\)%.*$", "", raw, flags=re.MULTILINE)
    b = unwrap(b, "ensuremath")
    b = keep_last_group(b, "raisebox")
    b = keep_last_group(b, "scalebox")
    b = keep_last_group(b, "rotatebox")
    # \mathchoice{text}{display}{script}{scriptscript} -> display variant
    b = keep_nth_group(b, "mathchoice", 2)
    b = SIZE_CMD.sub("", b)
    b = b.replace("\\nicefrac{", "\\frac{")
    b = re.sub(r"\\texts[cf]\s*\{", r"\\text{", b)
    b = b.replace("\\xspace", "").replace("\\m@th", "").replace("\\@", "")
    for a, c in DELIM_FIX:
        b = b.replace(a, c)
    if BAD_MACRO.search(b) or "@" in b:
        return "\\mathrm{" + re.sub(r"[^a-zA-Z]", "", name) + "}"
    return b


# Fallbacks for TeX primitives / package macros MathJax does not know.
EXTRA_MACROS = {
    "\\lgroup": "\\lparen",
    "\\rgroup": "\\rparen",
    "\\mathrlap": ["\\rlap{#1}", 1],
    # stmaryrd / wasysym / accents primitives MathJax lacks
    "\\lsem": "\\llbracket",
    "\\rsem": "\\rrbracket",
    "\\downspoon": "\\pitchfork",
    "\\nwspoon": "\\nwarrow",
    "\\sespoon": "\\searrow",
    "\\wideparen": ["\\widehat{#1}", 1],
    "\\accentset": ["\\overset{#1}{#2}", 2],
    "\\span": "\\mathrm{span}",
    "\\multicolumn": ["{#3}", 3],
    "\\lightning": "\\bigstar",
    "\\Gemini": "\\mathcal{G}",
    "\\nicefrac": ["\\frac{#1}{#2}", 2],
    "\\bm": ["\\boldsymbol{#1}", 1],
    "\\tricolon": "\\mathrel{\\blacktriangleright\\blacktriangleright}",
    "\\doubleplus": "\\mathbin{+\\!\\!+}",
    "\\orderby": ["#2\\,\\mathrel{\\sim}\\!\\,#1", 2],
    "\\orderuniqby": ["#2\\,\\mathrel{\\approx}\\!\\,#1", 2],
    "\\superimpose": ["{#1}", 2],
    "\\abracegrouptwo": ["\\left\\{\\begin{array}{l}#1\\\\#2\\end{array}\\right\\}", 2],
    "\\fold": "\\mathrel{\\sim}\\!\\!\\int",
    "\\thicksim": "\\sim",
    "\\token": ["\\mathtt{#1}", 1],
    "\\instr": ["\\mathtt{#1}", 1],
    "\\remainder": "\\mathsf{R}",
}


DELIM_FIX = [
    (r"\left\lsem", r"\left["),
    (r"\right\rsem", r"\right]"),
    (r"\left\langlebar", r"\left\langle"),
    (r"\right\ranglebar", r"\right\rangle"),
]


def build_macros(tags: list):
    """Parse preamble.tex and text/*.tex of the given tags for macro defs.

    Returns (macros, tex_defs): `macros` is a MathJax `tex.macros` config
    object (parameterized macros use the [expansion, nargs] form);
    `tex_defs` is the same definitions serialized back as native
    \\newcommand/\\DeclareMathOperator lines, injected into a hidden math
    block so MathJax registers them natively.
    """
    macros = dict(EXTRA_MACROS)
    defs = []
    seen = set(EXTRA_MACROS)
    for k, v in EXTRA_MACROS.items():
        if isinstance(v, list):
            defs.append(f"\\newcommand{{{k}}}[{v[1]}]{{{v[0]}}}")
        else:
            defs.append(f"\\newcommand{{{k}}}{{{v}}}")

    def tex_files(tag):
        r = subprocess.run(["git", "-C", REPO, "ls-tree", "-r", "--name-only", tag, "--", "preamble.tex", "text/"],
                           capture_output=True, text=True)
        return [p for p in r.stdout.split("\n") if p.endswith(".tex")]


    def add(name: str, raw_opts: str, nargs: int, raw: str, kind: str = "newcommand") -> None:
        key = name.replace("¬", "X")
        bare = key.lstrip("\\")
        if bare in SKIP_NAMES or key in seen:
            return
        seen.add(key)
        body = sanitize_macro(raw, bare).replace("¬", "X")
        if nargs > 0:
            macros[key] = [body, nargs]
            defs.append(f"\\newcommand{{\\{bare}}}{raw_opts}{{{body}}}")
        elif kind == "operatorname":
            macros[key] = "\\operatorname{" + raw.replace("¬", "X") + "}"
            defs.append(f"\\DeclareMathOperator{{\\{bare}}}{{{raw.replace('¬', 'X')}}}")
        else:
            macros[key] = body
            defs.append(f"\\newcommand{{\\{bare}}}{{{body}}}")

    for tag in tags:
        for path in tex_files(tag):
            src = git_show(tag, path)
            for m in re.finditer(
                r"\\(?:newcommand|renewcommand|providecommand)\*?\s*\{?(\\?[a-zA-Z¬]+)\}?"
                r"((?:\[[^\]]*\])*)\s*\{", src,
            ):
                try:
                    body, _ = read_group(src, m.end() - 1)
                except ValueError:
                    continue
                first_opt = re.match(r"\[(\d+)\]", m.group(2) or "")
                add(m.group(1), m.group(2) or "", int(first_opt.group(1)) if first_opt else 0, body)
            for m in re.finditer(r"\\DeclareMathOperator\*?\s*\{(\\?[a-zA-Z¬]+)\}\s*\{", src):
                try:
                    body, _ = read_group(src, m.end() - 1)
                except ValueError:
                    continue
                add(m.group(1), "", 0, body, kind="operatorname")
            for m in re.finditer(r"\\def\s*(\\[a-zA-Z¬]+)\s*\{", src):
                try:
                    body, _ = read_group(src, m.end() - 1)
                except ValueError:
                    continue
                add(m.group(1), "", 0, body)
    return macros, "\n".join(defs)


# ---------------------------------------------------------------- pairing

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def sim(a: str, b: str) -> float:
    ta = [t for t in re.split(r"[^a-z0-9]+", norm(a).lower()) if t]
    tb = set(t for t in re.split(r"[^a-z0-9]+", norm(b).lower()) if t)
    if not ta or not tb:
        return 0.0
    inter = sum(1 for t in ta if t in tb)
    return 2 * inter / (len(ta) + len(tb))


def pair(eq0: list, eq1: list):
    d0 = {e["label"]: e for e in eq0 if e["label"]}
    d1 = {e["label"]: e for e in eq1 if e["label"]}
    u0 = [e for e in eq0 if not e["label"]]
    u1 = [e for e in eq1 if not e["label"]]

    same, renumbered, changed, removed, added = [], [], [], [], []
    labels = sorted(set(d0) | set(d1),
                    key=lambda l: ((d0.get(l) or d1.get(l))["section"],
                                   (d0.get(l) or d1.get(l))["number"] or ""))
    for lab in labels:
        a, b = d0.get(lab), d1.get(lab)
        if a and b:
            rec = {"label": lab, "old": a, "new": b}
            if norm(a["body"]) == norm(b["body"]):
                (same if a["number"] == b["number"] else renumbered).append(rec)
            else:
                changed.append(rec)
        elif a:
            removed.append({"label": lab, "old": a})
        else:
            added.append({"label": lab, "new": b})

    used = set()
    for a in u0:
        best, br = None, 0.0
        for i, b in enumerate(u1):
            if i in used:
                continue
            r = sim(a["body"], b["body"])
            if r > br:
                best, br = i, r
        if best is not None and br > 0.85:
            used.add(best)
            b = u1[best]
            rec = {"label": None, "old": a, "new": b}
            if norm(a["body"]) == norm(b["body"]):
                (same if a["number"] == b["number"] else renumbered).append(rec)
            else:
                changed.append(rec)
        else:
            removed.append({"label": None, "old": a})
    for i, b in enumerate(u1):
        if i not in used:
            added.append({"label": None, "new": b})
    return same, renumbered, changed, removed, added


# ---------------------------------------------------------------- html

CSS = """
  :root { --bg:#1e1e24; --panel:#26262e; --line:#3a3a44; --txt:#e8e8ee; --dim:#9a9aa8; }
  * { box-sizing: border-box; }
  body { background:var(--bg); color:var(--txt); font:15px/1.5 -apple-system, "Segoe UI", sans-serif; margin:0; padding:24px; }
  h1 { font-size:22px; } h2 { font-size:18px; margin-top:36px; border-bottom:1px solid var(--line); padding-bottom:6px; }
  .meta { color:var(--dim); font-size:13px; }
  .toc { columns:4; font-size:13px; } .toc a { color:#8ab4ff; text-decoration:none; } .toc a:hover { text-decoration:underline; }
  .toc .num { color:var(--dim); }
  table { border-collapse:collapse; width:100%; table-layout:fixed; }
  th, td { border:1px solid var(--line); vertical-align:top; padding:8px; }
  th { background:var(--panel); text-align:left; }
  td.eqtitle, th.eqtitle { width:7%; font-family:ui-monospace, monospace; font-size:12px; word-break:break-all; }
  td.eq, th.eq { width:46.5%; }
  td.eq { background:#202027; }
  tr.changed td.eqtitle { border-left:4px solid #d8a72c; }
  tr.renum td.eqtitle { border-left:4px solid #6a7fd8; }
  tr.added   td.eqtitle { border-left:4px solid #4caf6d; }
  tr.removed td.eqtitle { border-left:4px solid #d05555; }
  tr.added td.eq.new { background:#24382a; } tr.removed td.eq.old { background:#3a2626; }
  td.empty { color:var(--dim); text-align:center; }
  .eqhead { display:flex; gap:8px; align-items:baseline; flex-wrap:wrap; margin-bottom:6px; }
  .eqnum { font-weight:700; color:#ffd479; font-family:ui-monospace, monospace; }
  .eqmeta { color:var(--dim); font-size:11px; }
  .label { color:#8ab4ff; font-size:11px; font-family:ui-monospace, monospace; }
  .eqrender { overflow-x:auto; padding:4px 0; }
  .raw summary { cursor:pointer; color:var(--dim); font-size:12px; }
  .raw pre { background:#17171c; padding:8px; overflow-x:auto; font-size:11px; white-space:pre-wrap; }
  details.filediff { margin:10px 0; border:1px solid var(--line); background:var(--panel); }
  details.filediff summary { cursor:pointer; padding:8px 12px; }
  pre.diff { background:#17171c; padding:10px; overflow-x:auto; font-size:12px; white-space:pre; }
  .legend span { display:inline-block; padding:2px 8px; margin-right:8px; font-size:12px; border-radius:3px; }
  .l-chg { background:#5d4a1e; } .l-add { background:#2e5d3a; } .l-del { background:#6b2f2f; } .l-ren { background:#2c3050; }
  .counters .cnt { margin-right:14px; white-space:nowrap; }
  .viewlbl { cursor:pointer; display:flex; gap:6px; align-items:baseline; }
  .viewcb { accent-color:#8ab4ff; }
  tr.viewed td.eq { display:none; }
  tr.viewed td.eqtitle { color:var(--dim); }
"""


def eq_cell(eq, side):
    if eq is None:
        return '<td class="empty">—</td>'
    num = eq["number"] or "(unnumbered)"
    lab = f'<span class="label">\\label{{{esc(eq["label"])}}}</span>' if eq["label"] else ""
    return (
        f'<td class="eq {side}">'
        f'<div class="eqhead"><span class="eqnum">{esc(num)}</span>'
        f'<span class="eqmeta">§{esc(eq["section"])} {esc(eq["section_title"])}</span>{lab}</div>'
        f'<span class="eqrender">\\[{esc(render_body(eq))}\\]</span>'
        f'<details class="raw"><summary>LaTeX source</summary><pre>{esc(eq["body"])}</pre></details>'
        f"</td>"
    )


def build_html(tag0, tag1, out_name):
    tmp = tempfile.mkdtemp(prefix="gpdiff_")
    d0, d1 = os.path.join(tmp, "a"), os.path.join(tmp, "b")
    os.makedirs(d0)
    os.makedirs(d1)
    git_archive(tag0, d0)
    git_archive(tag1, d1)

    eq0 = extract_equations(d0)
    eq1 = extract_equations(d1)
    same, renumbered, changed, removed, added = pair(eq0, eq1)
    macros, tex_defs = build_macros([tag0, tag1])

    r = subprocess.run(["git", "-C", REPO, "diff", tag0, tag1, "--", "text/", "preamble.tex"],
                       capture_output=True, text=True)
    prose = r.stdout

    def num_key(number):
        """Sort key: numeric sections 1,2,...,10,... first, then appendix
        letters A,B,...,Z; within a section by equation counter."""
        m = re.match(r"^([A-Za-z]|\d+)\.(\d+)$", number or "")
        if not m:
            return (2, 0, 0)
        sec, eq = m.group(1), int(m.group(2))
        if sec.isdigit():
            return (0, int(sec), eq)
        return (1, ord(sec.upper()) - 64, eq)

    def rec_key(rec):
        old, new = rec.get("old"), rec.get("new")
        return num_key((new or old)["number"])

    all_recs = ([("✎", "changed", r) for r in changed]
                + [("№", "renum", r) for r in renumbered]
                + [("＋", "added", r) for r in added]
                + [("－", "removed", r) for r in removed])
    all_recs.sort(key=lambda t: rec_key(t[2]))

    rows = []
    toc = []
    for icon, kind, rec in all_recs:
        old, new = rec.get("old"), rec.get("new")
        base = rec["label"] or (old or new)["number"] or "x"
        title = rec["label"] or f'unlabeled ({(old or new)["number"]})'
        rows.append(
            f'<tr id="eq-{esc(base.replace(":", "-"))}" class="{kind}">'
            f'<td class="eqtitle"><label class="viewlbl">'
            f'<input type="checkbox" class="viewcb" data-kind="{kind}" '
            f'data-id="eq-{esc(base.replace(":", "-"))}"> {esc(title)}</label></td>'
            + eq_cell(old, "old") + eq_cell(new, "new") + "</tr>"
        )
        a = "eq-" + base.replace(":", "-")
        nums = (f'({old["number"]} → {new["number"]})' if old and new
                else f'({(new or old)["number"]})')
        toc.append(f'<li><a href="#{a}">{icon} {esc(title)}</a> <span class="num">{esc(nums)}</span></li>')

    def counter(kind, icon, total):
        return (f'<span class="cnt">{icon} {kind}: <b>{total}</b> '
                f'(<b id="rev-{kind}">{total}</b> to review)</span>')

    summary = (
        f"<p class=\"counters\">"
        + " · ".join([
            counter("changed", "✎", len(changed)),
            counter("renum", "№", len(renumbered)),
            counter("added", "＋", len(added)),
            counter("removed", "－", len(removed)),
        ])
        + f" · {len(same)} unchanged ({tag0}: {len(eq0)} formulas, {tag1}: {len(eq1)})</p>\n"
        + '<ul class="toc">\n' + "\n".join(toc) + "\n</ul>"
    )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Gray Paper — {esc(tag0)} vs {esc(tag1)} diff</title>
<script>
window.GP_MACROS = {json.dumps(macros)};
MathJax = {{
  tex: {{ packages: {{'[+]': ['ams', 'newcommand', 'boldsymbol', 'bm', 'noundefined']}}, macros: window.GP_MACROS,
         // default maxBuffer is 5120 chars; large equations (e.g. B.9, C.16)
         // exceed it during macro expansion -> "internal buffer size exceeded"
         maxBuffer: 10 * 1024 * 1024 }},
  svg: {{ fontCache: 'global' }}
}};
</script>
<script id="MathJax-script" async src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-svg.js"></script>
<style>{CSS}</style>
</head>
<body>
<span style="display:none">\\[{esc(tex_defs)}\\]</span>
<h1>Gray Paper — {esc(tag0)} vs {esc(tag1)}</h1>
<p class="meta">Generated by <code>gp_diff.py</code> from git tags <code>{esc(tag0)}</code> and <code>{esc(tag1)}</code>.
Formulas are rendered by MathJax 3 with the paper's own macros from <code>preamble.tex</code>
(some TikZ/drawing macros fall back to a roman placeholder).
The bottom section embeds the full <code>git diff</code> of the LaTeX sources.</p>
<p class="legend">Legend: <span class="l-chg">✎ changed</span><span class="l-ren">№ renumbered only</span><span class="l-add">＋ added in {esc(tag1)}</span><span class="l-del">－ removed in {esc(tag1)}</span></p>
<h2>Summary</h2>
{summary}
<h2>Equations, side by side ({esc(tag0)} → {esc(tag1)})</h2>
<table>
<tr><th class="eqtitle">Label</th><th class="eq">{esc(tag0)}</th><th class="eq">{esc(tag1)}</th></tr>
{chr(10).join(rows)}
</table>
<h2>Full source diff (git diff {esc(tag0)} {esc(tag1)} -- text/ preamble.tex)</h2>
<details class="filediff"><summary><b>unified diff</b> (collapsed — click to expand)</summary><pre class="diff">{esc(prose)}</pre></details>
<script>
(function() {{
  var KEY = 'gpdiff-viewed-{tag0}-{tag1}';
  var saved = {{}};
  try {{ saved = JSON.parse(localStorage.getItem(KEY) || '{{}}'); }} catch (e) {{}}
  var boxes = document.querySelectorAll('.viewcb');
  function refresh() {{
    var kinds = {{}};
    boxes.forEach(function(b) {{
      var k = b.getAttribute('data-kind');
      kinds[k] = kinds[k] || {{ total: 0, viewed: 0 }};
      kinds[k].total++;
      if (b.checked) kinds[k].viewed++;
      var row = document.getElementById(b.getAttribute('data-id'));
      if (row) row.classList.toggle('viewed', b.checked);
    }});
    Object.keys(kinds).forEach(function(k) {{
      var el = document.getElementById('rev-' + k);
      if (el) el.textContent = kinds[k].total - kinds[k].viewed;
    }});
  }}
  boxes.forEach(function(b) {{
    var id = b.getAttribute('data-id');
    if (saved[id]) b.checked = true;
    b.addEventListener('change', function() {{
      saved[id] = b.checked;
      try {{ localStorage.setItem(KEY, JSON.stringify(saved)); }} catch (e) {{}}
      refresh();
    }});
  }});
  refresh();
}})();
</script>
</body>
</html>
"""
    with open(out_name, "w", encoding="utf-8") as f:
        f.write(doc)
    return dict(out=out_name, bytes=len(doc), eq0=len(eq0), eq1=len(eq1),
                same=len(same), renumbered=len(renumbered), changed=len(changed),
                added=len(added), removed=len(removed))


def ensure_repo(path: str) -> str:
    """Make sure `path` is a git clone of the graypaper repo; clone it if
    missing. Returns the path."""
    path = os.path.abspath(path)
    if os.path.isdir(os.path.join(path, ".git")):
        return path
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    print(f"Cloning graypaper into {path} ...", file=sys.stderr)
    subprocess.run(["git", "clone", GRAYPAPER_URL, path], check=True)
    return path


def set_repo(path: str) -> None:
    global REPO
    REPO = ensure_repo(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tag0", default="v0.8.0")
    ap.add_argument("--tag1", default="v0.8.1")
    ap.add_argument("--repo", default=_default_repo(),
                    help="path to a local clone of gavofyork/graypaper "
                         "(default: $GP_REPO, ../graypaper, or ~/Repositories/graypaper)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    set_repo(os.path.abspath(args.repo))
    out = args.out or os.path.join(
        '.', 'docs', f"gp-{args.tag0.lstrip('v')}-vs-{args.tag1.lstrip('v')}.html")
    stats = build_html(args.tag0, args.tag1, out)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
