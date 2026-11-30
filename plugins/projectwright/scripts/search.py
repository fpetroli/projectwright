#!/usr/bin/env python3
"""search — finds the passages of the wiki closest to a question. Read-only.

Usage (from the project root, or with --root):
    python3 search.py "<the passage that would answer>" [--angle "<other angle>"]... [--limit 5]
                      [--related 3] [--format md|json]
    python3 search.py --hook      (PostToolUse hook on Grep, Glob and Bash: when Claude searches
                                   the wiki by text, adds the related passages the search did not
                                   return; never fails)

How to write the search (root CLAUDE.md, rule 14): not the question, but the passage
of a note that would answer it, written in the language of the wiki — an imagined
answer looks like the notes far more than a question does. Its results come first.
Each --angle is another search, short, from a different angle of the same need: the
notes they find that the main search did not are added after its results, as
"related", so that they widen the picture without pushing the best results down.
(On a set of real questions: the question as it is found 14 of 19 expected notes in
the first five, an imagined answer 16, with the right note first in most cases;
angles merged on an equal footing diluted it to 15, angles added after kept 16.
On notes picked at random, searched blind by a session that did not know the wiki:
a first round found 8 of 12, a second round written in the words of the first
results 10 of 12 — so, when the first results do not answer, search again in the
words the notes use.)

The wiki (wiki/ and wiki-sources/) is split into passages, one per section of a
note, each carrying the title of its note. Two searches run together: a word search
(BM25, standard library only, computed on the fly) and, when the optional content
search is installed and the wiki is large enough (rag.py), a search by closeness of
content through the local embedding service. Their rankings are merged (reciprocal
rank fusion). Without the content search the word search alone is used. Every result names its note —
title, path, section, the links of the note — so that Claude can open the note
and follow the wiki from there.

Claude runs this search together with its own search of the wiki (root CLAUDE.md).
The hook is the safety net when it forgets: after a text search in the wiki (Grep,
Glob, or grep/rg/find in Bash) it runs this search on the same words and adds the
passages close enough to them — at least HOOK_MIN_WORDS distinct words of the query
(fewer when the query has fewer), and a score of at least HOOK_SCORE_PER_WORD for each of them — that the
text search did not already return.
"""
import argparse
import json
import math
import os
import re
import shlex
import sys
import unicodedata
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pwlib  # noqa: E402
import rag    # noqa: E402

SECTION = re.compile(r"\n(?=#{1,4} |\*\*[^*\n]{2,60}\*\*\s*[—:-])")
WORD = re.compile(r"\w+", re.UNICODE)
STEM = 6            # words are compared on their first letters: a light stemming for any language
MAX_PASSAGE = 1500  # characters of a passage used for ranking
EXCERPT = 240       # characters of a passage shown in a result
K1, B = 1.5, 0.75
HOOK_LIMIT = 3       # passages the hook gives Claude at most
HOOK_MIN_WORDS = 2   # distinct words of the query a passage must contain (fewer if the query has fewer)
HOOK_SCORE_PER_WORD = 3.5  # minimum score of a passage for the hook, per required word
HOOK_MIN_SIMILARITY = 0.45 # ...or this closeness of content (cosine), for passages found by the content search
DEPTH = 30                 # results of each search taken into the merge
RRF_K = 60
WIKI_DIRS = ("wiki", "wiki-sources")
SEARCH_COMMANDS = {"grep", "egrep", "fgrep", "rg", "ag", "find"}   # and "git grep"
COMMON = 0.2       # a word found in more than this share of the passages is too common to tell them apart


def normalise(text):
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def tokens(text):
    return [w[:STEM] for w in WORD.findall(normalise(text)) if len(w) > 1 and not w.isdigit()]


def heading_of(chunk):
    first = chunk.lstrip().split("\n", 1)[0].strip()
    m = re.match(r"#{1,4} (.+)", first) or re.match(r"\*\*([^*]+)\*\*", first)
    return m.group(1).strip() if m else ""


def note_passages(root, path):
    """The passages of one note: one per section, each with the title, path and links of the note."""
    fm, _err, text = pwlib.read_frontmatter(path)
    fm = fm or {}
    title = str(fm.get("title") or Path(path).stem)
    body = pwlib.body_of(text)
    links = sorted({m.group(1).strip() for m in pwlib.WIKILINK.finditer(text)})
    note = {"note": Path(path).stem, "title": title, "path": pwlib.rel(root, path), "links": links}
    out = []
    for chunk in SECTION.split("\n" + body):
        chunk = chunk.strip()
        if len(chunk) >= 30:
            out.append(dict(note, section=heading_of(chunk), text=chunk))
    return out


def passages(root):
    """Every passage of the wiki: one per section of each note."""
    out = []
    for path in pwlib.wiki_files(root):
        out += note_passages(root, path)
    return out


class WordIndex:
    """BM25 over the passages."""

    def __init__(self, items):
        self.items = items
        self.docs = [Counter(tokens(p["title"] + "\n" + p["text"][:MAX_PASSAGE])) for p in items]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0
        self.df = Counter(w for d in self.docs for w in d)

    def scores(self, question):
        """For each passage, (score, number of distinct words of the question it contains)."""
        n = len(self.docs)
        words = set(tokens(question))
        idf = {w: math.log(1 + (n - self.df[w] + 0.5) / (self.df[w] + 0.5))
               for w in words if w in self.df and self.df[w] <= COMMON * n}
        out = []
        for d, length in zip(self.docs, self.lengths):
            s, found = 0.0, 0
            for w, i in idf.items():
                tf = d.get(w)
                if tf:
                    found += 1
                    s += i * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / self.avg))
            out.append((s, found))
        return out


def rank(items, scores):
    """Passages by score, the best passage of each note first; one result per note."""
    seen, out = set(), []
    for i in sorted(range(len(items)), key=lambda i: -scores[i][0]):
        if scores[i][0] <= 0:
            break
        p = items[i]
        if p["note"] in seen:
            continue
        seen.add(p["note"])
        out.append((p, scores[i]))
    return out


def excerpt(text):
    flat = " ".join(text.split())
    return flat if len(flat) <= EXCERPT else flat[:EXCERPT].rsplit(" ", 1)[0] + " …"


def result(p, score):
    s, found = score
    return {"note": p["note"], "title": p["title"], "path": p["path"], "section": p["section"],
            "excerpt": excerpt(p["text"]), "links": p["links"], "score": round(s, 3), "words": found,
            "similarity": None, "via": ["words"]}


def merge(by_words, by_content, limit):
    """Reciprocal rank fusion of the two rankings, one result per note."""
    points, best = {}, {}
    for r_list, via in ((by_words, "words"), (by_content, "content")):
        for i, r in enumerate(r_list):
            points[r["note"]] = points.get(r["note"], 0.0) + 1.0 / (RRF_K + i + 1)
            if r["note"] in best:
                best[r["note"]]["via"].append(via)
                if via == "content":
                    best[r["note"]]["similarity"] = r["similarity"]
            else:
                best[r["note"]] = dict(r)
    return [best[n] for n in sorted(points, key=lambda n: -points[n])][:limit]


def search(root, question, limit=5, wait=True):
    """The passages closest to the question, one per note: by words and, when available, by content."""
    items = passages(root)
    if not items:
        return []
    by_words = [result(p, s) for p, s in rank(items, WordIndex(items).scores(question))[:DEPTH]]
    found = rag.search(root, question, DEPTH, wait=wait)
    if not found:
        return by_words[:limit]
    by_content = [dict(r, score=0.0, words=0, via=["content"]) for r in found]
    return merge(by_words, by_content, limit)


def search_many(root, main, angles=(), limit=5, related=3):
    """The results of the main search, then up to `related` notes found only by the angles."""
    results = [dict(r, found_by="main") for r in search(root, main, limit)]
    if not angles or related <= 0:
        return results
    seen = {r["note"] for r in results}
    points, best = {}, {}
    for angle in angles:
        for i, r in enumerate(search(root, angle, DEPTH // 3, wait=False)):
            if r["note"] in seen:
                continue
            points[r["note"]] = points.get(r["note"], 0.0) + 1.0 / (RRF_K + i + 1)
            best.setdefault(r["note"], dict(r, found_by="angle"))
    return results + [best[n] for n in sorted(points, key=lambda n: -points[n])][:related]


def render_md(results):
    if not results:
        return "_no passage found_"
    lines, related = [], False
    for r in results:
        if r.get("found_by") == "angle" and not related:
            lines.append("\nRelated, from the other angles:")
            related = True
        where = r["path"] + (" — " + r["section"] if r["section"] else "")
        lines.append("- **%s** (`%s`)\n  %s" % (r["title"], where, r["excerpt"]))
    return "\n".join(lines)


def query_words(text):
    """The words of a search pattern (regular expression or glob), as a query."""
    return " ".join(w for w in re.split(r"[^\w]+|\\[bwsdBWSD]", text or "") if len(w) > 1)


def in_wiki(root, path):
    """True when a search over `path` covers the wiki (no path: the project root)."""
    if not path:
        return True
    p = Path(path) if os.path.isabs(path) else Path(root) / path
    try:
        p = p.resolve()
        r = Path(root).resolve()
    except OSError:
        return False
    if p == r:
        return True
    return any(p == r / d or r / d in p.parents for d in WIKI_DIRS)


def search_segments(command):
    """The parts of a shell command that run a search program (grep, rg, ag, find, git grep).

    Only the program at the start of each simple command counts, so that a command that
    merely mentions one of them (a commit message, a script) is not taken for a search;
    a here-document is never read as commands.
    """
    command = command.split("<<", 1)[0]
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    segments, current = [], []
    for t in tokens + [";"]:
        if t and set(t) <= set("|&;()"):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(t)
    out = []
    for seg in segments:
        while seg and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[0]):  # VAR=value before the program
            seg = seg[1:]
        if not seg:
            continue
        prog = os.path.basename(seg[0])
        if prog in SEARCH_COMMANDS:
            out.append(seg[1:])
        elif prog == "git":
            rest = seg[1:]
            while rest and rest[0].startswith("-"):  # git options before the subcommand (-C <dir>, -c <x>, …)
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            if rest and rest[0] == "grep":
                out.append(rest[1:])
    return out


def bash_query(root, command):
    """The query of a grep/rg/ag/find command over the wiki, or ""."""
    for args in search_segments(command):
        if not any(d in a for a in args for d in WIKI_DIRS):
            continue
        words = []
        for i, x in enumerate(args):
            if x.startswith("-") or any(d in x for d in WIKI_DIRS) or "/" in x or x.endswith(".md"):
                continue
            if i and args[i - 1] in ("-m", "-A", "-B", "-C", "--max-count", "-type", "-maxdepth", "-mindepth"):
                continue
            words.append(x)
        query = query_words(" ".join(words))
        if query:
            return query
    return ""


def tool_query(root, data):
    """The query of a text search of the wiki made by a tool, or ""."""
    tool, inp = data.get("tool_name"), data.get("tool_input") or {}
    if tool == "Grep" and in_wiki(root, inp.get("path")):
        return query_words(inp.get("pattern", ""))
    if tool == "Glob" and (in_wiki(root, inp.get("path")) and any(d in (inp.get("path") or "") + inp.get("pattern", "") for d in WIKI_DIRS)):
        return query_words(re.sub(r"\.md\b|\b(wiki|sources|components|decisions|questions|tasks)\b", " ", inp.get("pattern", "")))
    if tool == "Bash":
        return bash_query(root, inp.get("command", ""))
    return ""


def close_enough(r, query_size):
    needed = min(HOOK_MIN_WORDS, query_size)
    by_words = r["words"] >= needed and r["score"] >= HOOK_SCORE_PER_WORD * needed
    return by_words or (r["similarity"] or 0) >= HOOK_MIN_SIMILARITY


def hook_context(root, query, already=""):
    """The related passages to add after a text search, or "" when none is close enough.

    `already` is the output of the search: notes it already returned are left out.
    """
    query = (query or "").strip()
    size = len({w for w in tokens(query)})
    if not size:
        return ""
    found = [r for r in search(root, query, HOOK_LIMIT + 5)
             if close_enough(r, size) and r["path"] not in already and r["note"] not in already][:HOOK_LIMIT]
    if not found:
        return rag.warning(root)
    warn = rag.warning(root)
    lines = ([warn] if warn else []) + [
             "projectwright — related passages of the wiki that this search did not return "
             "(search.py, by words and content, on \"%s\"). Check whether they are relevant; open a note to read it in full "
             "and follow its links:" % query]
    for r in found:
        where = r["path"] + (" § " + r["section"] if r["section"] else "")
        lines.append("- %s (%s): %s" % (r["title"], where, excerpt(r["excerpt"])[:160]))
    return "\n".join(lines)


def run_hook():
    """PostToolUse on Grep, Glob and Bash: never fails, prints nothing when there is nothing to add."""
    pwlib.setup_output()
    try:
        data = json.loads(sys.stdin.read() or "{}")
        root = pwlib.find_root(None, hook=True)
        if root is None or pwlib.check_python():
            return 0
        query = tool_query(root, data)
        if not query:
            return 0
        already = json.dumps(data.get("tool_response", ""), ensure_ascii=False)
        text = hook_context(root, query, already)
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "additionalContext": text}}, ensure_ascii=False))
    except Exception:
        pass
    return 0


def main():
    pwlib.ensure_python()
    if "--hook" in sys.argv[1:]:
        return run_hook()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("question", help="the passage that would answer (an imagined answer), in the language of the wiki")
    ap.add_argument("--angle", action="append", default=[], help="another, short search from a different angle")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--related", type=int, default=3, help="notes found only by the angles, added after")
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--root")
    args = ap.parse_args()
    root, _project, _schema = pwlib.start(args.root)
    results = search_many(root, args.question, args.angle, args.limit, args.related)
    warn = rag.warning(root)
    if warn:
        print(warn, file=sys.stderr)
    print(json.dumps(results, ensure_ascii=False, indent=2) if args.format == "json" else render_md(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
