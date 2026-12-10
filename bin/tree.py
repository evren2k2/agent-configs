#!/usr/bin/env python3
"""tree.py — rebuild context by topic: the node tree behind a tree-mode checkpoint.

A project whose vault folder holds `tree/` is in TREE MODE. Its open work is a tree of
small node files (`projects/<p>/tree/<id>.md`, frontmatter `id` and `parent`), each
holding what is settled and open for one topic, how to resume it, and its state.

Why. A checkpoint is serial: it carries what the last session did. Work is not: the
owner moves from topic to topic and comes back (2026-12-09: "context rebuilds that are
not serial, but rather nodes on the tree, if we jump from topic to topic"; a topic set
aside should be rebuilt "without carrying it in serial checkpoints until we return to
that node"). So in tree mode the checkpoint is a CURSOR (which nodes, what was in flight)
and one read returns everything needed to resume those nodes and nothing else:

  1. the path of nodes from the root down to each node asked for;
  2. the owner's words those nodes cite, and only those. A node cites a legacy record
     item as `ledger 23` (ranges and lists work: `ledger 5, 6, 14–16`) and an entry of
     the message log (bin/said.py) as `said 2026-12-09 15:44:51`;
  3. what the checkpoint says was in flight;
  4. what the owner has typed since that checkpoint, which no node can have filed yet.

Every part is bounded by something other than the age of the project: a node by its
write-time budget, the path by the depth of the tree, the quotes by what the nodes on
the path cite, the tail by the time since the last checkpoint.

The risk this design carries is filing: a standing statement that no node cites is not in
any rebuild (it stays in the log, findable by search). `sweep` lists, at the moment a
checkpoint is written, the owner's messages since the previous one that nothing cites.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

TREE_DIR, SAID_DIR = "tree", "said"
MORE = "… "
SECOND_LOOK = 12           # lines of "typed before the checkpoint, cited by no node" in a rebuild
REPLIES = "replies"        # said/replies/YYYY-MM.md: what each message answered (bin/said.py)
# How much of the answered message a rebuild shows. Not a fixed length: measured on a month
# of transcripts (2026-12-09), the owner's by-number answers ("1. yes 2. no") referred to a
# numbered list that began a median 646 characters before the end of the reply; a 400-char
# tail held the whole list in 28% of 25 cases, 1,200 in 84%, 2,000 in 92%. So the excerpt
# starts where the reply's last numbered list or last heading section starts (whichever is
# earlier), is capped at ANSWERED_CAP from the end, and falls back to ANSWERED_TAIL when the
# reply has neither. Over 632 replies that gives a median of 800 characters, 2,000 at the
# 90th percentile, the whole reply in 23%. The whole is always one lookup away.
ANSWERED_CAP, ANSWERED_TAIL = 2_000, 800
_LIST_LINE = re.compile(r"\s*(\*\*)?\d+[.)]\s")

_FM_RE = re.compile(r"\A---\n(.*?)\n---[ \t]*\n?", re.S)
_LEDGER_CITE = re.compile(r"\bledger\s+(\d+(?:\s*(?:,|and|to|–|-)\s*\d+)*)", re.I)
_SAID_CITE = re.compile(r"\bsaid\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?)")
_SAID_HEAD = re.compile(r"(?m)^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) · session \S+[ \t]*$")
STAMP = "%Y-%m-%d %H:%M:%S"


# ------------------------------------------------------------------ the tree
def tree_dir(ctx: Path) -> Path:
    return ctx.parent / TREE_DIR


def load(ctx: Path) -> dict[str, dict]:
    """id -> node, for every note in the project's tree/ that has frontmatter."""
    nodes: dict[str, dict] = {}
    d = tree_dir(ctx)
    if not d.is_dir():
        return nodes
    for f in sorted(d.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        m = _FM_RE.match(text)
        if not m:
            continue
        fm = {}
        for ln in m.group(1).splitlines():
            k, sep, v = ln.partition(":")
            if sep:
                fm[k.strip()] = v.strip()
        nid = fm.get("id") or f.stem
        nodes[nid] = {"id": nid, "parent": fm.get("parent") or "none", "title": fm.get("title", ""),
                      "status": fm.get("status", ""), "path": f, "body": text[m.end():].strip()}
    return nodes


def is_root(node: dict, nodes: dict) -> bool:
    return node["parent"] not in nodes


def root_id(nodes: dict) -> str | None:
    return next((n["id"] for n in nodes.values() if is_root(n, nodes)), None)


def path_to(nodes: dict, nid: str) -> list[str]:
    """Ids from the root down to `nid` (a cycle in the parent links ends the walk)."""
    out: list[str] = []
    while nid in nodes and nid not in out:
        out.insert(0, nid)
        nid = nodes[nid]["parent"]
    return out


def menu(nodes: dict, limit: int = 12) -> str:
    """A short list of ids to choose from: the root and its children."""
    r = root_id(nodes)
    ids = ([r] if r else []) + [n["id"] for n in nodes.values() if n["parent"] == r]
    shown = ", ".join(ids[:limit])
    return shown + (f", {MORE}{len(nodes) - limit} more in {TREE_DIR}/" if len(nodes) > limit else "")


# ------------------------------------------------------------------ citations
def ledger_cites(text: str) -> list[int]:
    """Legacy record items cited in `text`, in order of first mention."""
    out: list[int] = []
    for m in _LEDGER_CITE.finditer(text):
        for a, b in re.findall(r"(\d+)(?:\s*(?:to|–|-)\s*(\d+))?", m.group(1)):
            lo, hi = int(a), int(b or a)
            for i in range(lo, hi + 1) if 0 <= hi - lo <= 500 else (lo,):
                if i not in out:
                    out.append(i)
    return out


def said_cites(text: str) -> list[str]:
    """Message-log entries cited in `text` (to the minute or the second)."""
    out: list[str] = []
    for m in _SAID_CITE.finditer(text):
        s = re.sub(r"\s+", " ", m.group(1))
        if s not in out:
            out.append(s)
    return out


# ------------------------------------------------------------------ the message log
def _entries(f: Path, since: str | None = None) -> list[tuple[str, str]]:
    """(time, body) for each entry of one monthly file."""
    if not f.is_file():
        return []
    text = f.read_text(encoding="utf-8")
    heads = list(_SAID_HEAD.finditer(text))
    return [(h.group(1), text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)].strip())
            for i, h in enumerate(heads) if not (since and h.group(1) <= since)]


def said_entries(ctx: Path, months: set[str] | None = None, since: str | None = None) -> list[dict]:
    """Entries of the project's message log, oldest first, each with the message it
    answered. `months` (YYYY-MM) or `since` (a time) limits which monthly files are opened,
    so a lookup never reads the whole log."""
    d = ctx.parent / SAID_DIR
    out: list[dict] = []
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.md")):
        if months is not None and f.stem not in months:
            continue
        if since and f.stem < since[:7]:
            continue
        said = _entries(f, since)
        if not said:
            continue
        replies = {t: "\n".join(ln[2:] if ln.startswith("> ") else ln.lstrip(">") for ln in body.splitlines())
                   for t, body in _entries(d / REPLIES / f.name, since)}
        out += [{"stamp": t, "text": body, "reply": replies.get(t, ""), "file": f} for t, body in said]
    return out


# ---- a node line carries the owner's operative words; the citation says where they are from
# The owner's messages usually cover several topics, and a node cites one for a single
# point. Printing every cited message whole made a topic's rebuild a list of long quotes
# about other topics too (2026-12-09: 3k characters per cited message, one message under
# three nodes), which is what the owner asked this record not to be ("without just a
# massive list of quotes from me"). So:
#   * a node line that QUOTES the owner next to its citation already holds the words. The
#     rebuild does not reprint that message; it CHECKS the quote against the log, so a
#     quote the owner never typed is reported instead of trusted;
#   * a node line that cites a message without quoting from it gets the message printed,
#     with the part of the reply it answered.
# The whole message is always one lookup away (`items`).
_QUOTED = re.compile(r'"([^"]{8,})"|“([^”]{8,})”')
_BLOCK_START = re.compile(r"(?m)^(?:\s*(?:[-*]|\d+[.)])\s|\s*$)")


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"[\s*_`]+", " ", text).strip().lower()


def grounding(ctx: Path, nodes: dict, ids: list[str], ledger: dict[int, str]) -> tuple[set, list[str]]:
    """Check what nodes `ids` quote next to their citations, of either kind.

    -> ({cited sources a node quotes words from: a time for the message log, an int for a
    record item}, [a line for each quote found in nothing its block cites]). A block is a
    list item or paragraph of a node; a quote is at least 8 characters inside double
    quotation marks and is split where the node elided it ("..." or "…")."""
    by_month: dict[str, list[dict]] = {}

    def said_text(stamp: str) -> str:
        if stamp[:7] not in by_month:
            by_month[stamp[:7]] = said_entries(ctx, months={stamp[:7]})
        e = next((e for e in by_month[stamp[:7]] if e["stamp"].startswith(stamp)), None)
        return _norm(e["text"]) if e else ""

    quoted: set = set()
    unfound: list[str] = []
    for nid in ids:
        body = nodes[nid]["body"]
        cuts = [m.start() for m in _BLOCK_START.finditer(body)] + [len(body)]
        for i in range(len(cuts) - 1):
            block = body[cuts[i]:cuts[i + 1]]
            texts: dict = {st: said_text(st) for st in said_cites(block)}
            texts.update({n: _norm(ledger[n]) for n in ledger_cites(block) if n in ledger})
            if not any(texts.values()):
                continue
            pieces = [p.strip() for q in _QUOTED.findall(block) for p in re.split(r"\.\.\.|…", q[0] or q[1])
                      if len(p.strip()) >= 8]
            for piece in pieces:
                hit = [src for src, t in texts.items() if _norm(piece) in t]
                quoted.update(hit)
                if not hit:
                    names = ", ".join(f"ledger {x}" if isinstance(x, int) else f"said {x}" for x in texts)
                    unfound.append(f'{nid}: "{piece[:90]}{MORE if len(piece) > 90 else ""}" is not in {names}')
    return quoted, unfound


def answered_part(reply: str) -> tuple[str, bool]:
    """The end of an answered message that the owner was most likely answering.
    -> (text, True when something before it was left out). See ANSWERED_CAP."""
    pos, cur, last_list = 0, None, None
    for ln in reply.split("\n"):
        if _LIST_LINE.match(ln):
            if cur is None:
                cur = pos
        elif ln.strip() and not ln.startswith(("   ", "\t")):      # a new block ends a list
            if cur is not None:
                last_list, cur = cur, None
        pos += len(ln) + 1
    if cur is not None:
        last_list = cur
    head = max(reply.rfind("\n## "), reply.rfind("\n### "))
    starts = ([last_list] if last_list is not None else []) + ([head + 1] if head >= 0 else [])
    start = min(starts) if starts else max(0, len(reply) - ANSWERED_TAIL)
    start = max(start, len(reply) - ANSWERED_CAP)
    if 0 < start < len(reply) and reply[start - 1] != "\n":       # cut inside a line: start at the next one
        nl = reply.find("\n", start)
        start = nl + 1 if 0 <= nl < len(reply) - 1 else start
    return reply[start:].strip(), start > 0


def _said_block(e: dict, whole_reply: bool = False) -> str:
    whole = f'`--items "{e["stamp"]}"`'
    if not e["reply"]:
        return f"said {e['stamp']}:\n{e['text']}"
    if whole_reply:
        return f"said {e['stamp']}, in reply to:\n{e['reply']}\n\nThe owner:\n{e['text']}"
    part, cut = answered_part(e["reply"])
    note = f" (the end of that message; the whole: {whole})" if cut else ""
    quoted = "\n".join("  | " + ln for ln in part.splitlines())
    return f"said {e['stamp']}, in reply to{note}:\n{quoted}\nThe owner:\n{e['text']}"


def _fit(blocks: list[str], room: int) -> tuple[list[str], int]:
    """Blocks, in order, while they fit in `room` chars. -> (kept, left out)."""
    kept, used = [], 0
    for b in blocks:
        if used + len(b) + 2 > max(room, 0):
            break
        kept.append(b)
        used += len(b) + 2
    return kept, len(blocks) - len(kept)


def quotes(ctx: Path, ledger: dict[int, str], nums: list[int], stamps: list[str],
           whole_reply: bool = False) -> tuple[list[str], list[str]]:
    """The cited texts -> (blocks, citations that resolved to nothing). `whole_reply`
    prints the message each log entry answered in full instead of the part answered."""
    blocks, missing = [], []
    for n in nums:
        if n in ledger:
            blocks.append(ledger[n])
        else:
            missing.append(f"ledger {n}")
    by_month: dict[str, list[dict]] = {}
    for s in stamps:
        month = s[:7]
        if month not in by_month:
            by_month[month] = said_entries(ctx, months={month})
        hit = next((e for e in by_month[month] if e["stamp"].startswith(s)), None)
        if hit:
            blocks.append(_said_block(hit, whole_reply))
        else:
            missing.append(f"said {s}")
    return blocks, missing


# ------------------------------------------------------------------ the rebuild
def render(ctx: Path, *, label: str, header: str, state: str, ledger: dict[int, str],
           cursor: list[str], written: str | None, node: str | None, budget: int,
           prev_written: str | None = None) -> str:
    """One read that resumes a topic. `node` asks for a topic other than the checkpoint's."""
    nodes = load(ctx)
    asked = [node] if node else (cursor or [root_id(nodes)])
    unknown = [a for a in asked if a not in nodes]
    asked = [a for a in asked if a in nodes] or [root_id(nodes)]

    order: list[str] = []                       # root first, each node once
    for a in asked:
        for nid in path_to(nodes, a):
            if nid not in order:
                order.append(nid)

    head = [f"# {label}: rebuild by topic  (checkpoint {header})",
            f"Nodes: {', '.join(asked)}" + ("" if node else "  (the ones the checkpoint was written in)") + ".",
            "Below, in full: the path from the root to them, the owner's words those nodes cite, "
            + ("" if node else "what was in flight, ") + "and what the owner has typed since the "
            "checkpoint. That is the whole rebuild; do not also read the node files or working-context.md.",
            f"Another topic: vault_checkpoint(project=\"{label}\", node=\"<id>\") — ids: {menu(nodes)}."]
    if unknown:
        head.append(f"NOT A NODE: {', '.join(unknown)} (named by the checkpoint or the call).")
    roots = [n["id"] for n in nodes.values() if is_root(n, nodes)]
    if len(roots) > 1:
        head.append(f"MORE THAN ONE ROOT: {', '.join(roots[:8])}. A node without a `parent:` naming another "
                    f"node is read as a root, and its rebuild lacks the real root's lines; fix its `parent:`.")
    if node and cursor:
        head.append(f"The newest checkpoint was written in: {', '.join(cursor)}; its in-flight state is not shown here.")

    parts = ["\n".join(head)]
    for nid in order:
        n = nodes[nid]
        parts.append(f"{'=' * 8} {TREE_DIR}/{n['path'].name}\n{n['body']}")
    if state and not node:
        parts.append(f"{'=' * 8} In flight when the checkpoint was written\n{state.strip()}")
    # A second look. Whoever wrote the checkpoint was shown the owner's messages since the
    # one before it that no node cites, and judged them not standing. That judgement is the
    # one place a statement can drop out of every rebuild, so the next reader sees the same
    # list once more, a line each.
    all_said: list[str] = []
    for n in nodes.values():
        all_said += said_cites(n["body"])
    passed = []
    if written and prev_written:
        passed = [e for e in said_entries(ctx, since=prev_written)
                  if e["stamp"] <= written and not any(e["stamp"].startswith(c) for c in all_said)]
    passed_part = ""
    if passed:
        rows = [f"  said {e['stamp']}  " + re.sub(r"\s+", " ", e["text"])[:150] + (MORE if len(e["text"]) > 150 else "")
                for e in passed[-SECOND_LOOK:]]
        passed_part = (f"{'=' * 8} Typed by the owner before the checkpoint and cited by no node ({len(passed)}; "
                       f"first lines). If one is a decision or a constraint, file it in its node now\n"
                       + (f"{MORE}{len(passed) - SECOND_LOOK} earlier\n" if len(passed) > SECOND_LOOK else "")
                       + "\n".join(rows))
    room = budget - sum(len(p) + 2 for p in parts) - len(passed_part) - 900

    # What the owner typed after the checkpoint: nothing has filed it yet.
    tail = [_said_block(e) for e in said_entries(ctx, since=written)] if written else []
    # The citations of the nodes asked for come before their ancestors': if anything has
    # to be left out for room, it is the most general.
    cite_order = [a for a in asked] + [nid for nid in reversed(order) if nid not in asked]
    nums: list[int] = []
    stamps: list[str] = []
    for nid in cite_order:
        nums += [i for i in ledger_cites(nodes[nid]["body"]) if i not in nums]
        stamps += [s for s in said_cites(nodes[nid]["body"]) if s not in stamps]
    # A message a node quotes from is not reprinted: the node holds the words and the quote
    # is checked. One cited without a quote is printed.
    ground, unfound = grounding(ctx, nodes, order, ledger)
    quoted = [f"ledger {n}" for n in nums if n in ground] + [f"said {st}" for st in stamps if st in ground]
    cited, missing = quotes(ctx, ledger, [n for n in nums if n not in ground],
                            [st for st in stamps if st not in ground])

    tail_kept, tail_left = _fit(list(reversed(tail)), room // 2 if cited else room)
    tail_kept.reverse()
    cited_kept, cited_left = _fit(cited, room - sum(len(b) + 2 for b in tail_kept))

    # Say how much of the record no node cites at all: on a project whose record has not
    # been filed into its tree yet, an honest rebuild must not read as a complete one.
    everywhere: set[int] = set()
    for n in nodes.values():
        everywhere.update(ledger_cites(n["body"]))
    loose = [i for i in ledger if i not in everywhere]
    total = len(ledger)
    line = (f"{'=' * 8} The owner's words these nodes cite and do not quote ({len(cited)}"
            + (f"; the record holds {total} numbered items" if total else "") + ")")
    if quoted:
        line += (f"\nQuoted in the nodes above and checked against the source, so not repeated here "
                 f"({len(quoted)}): {', '.join(quoted[:30])}"
                 + (f", {MORE}{len(quoted) - 30} more" if len(quoted) > 30 else "")
                 + f". Any of them whole: `checkpoint.py read --project {label} --items \"<n or time>\"`.")
    if unfound:
        line += (f"\nQUOTE NOT FOUND in what it is cited from ({len(unfound)}); fix the quote or the citation:\n"
                 + "\n".join("  " + u for u in unfound[:8]) + (f"\n  {MORE}{len(unfound) - 8} more" if len(unfound) > 8 else ""))
    if loose:
        line += (f"\n{len(loose)} of the {total} record items are cited by NO node, so no rebuild shows them"
                 + (": most of the record is not filed into the tree yet. Until it is, treat this rebuild as "
                    "incomplete and look things up" if len(loose) * 2 > total else "; they were left out when the "
                    "record was filed, or are new")
                 + f" (`checkpoint.py read --project {label} --items <n,n,…>`, or search working-context).")
    if cited_left:
        line += (f"\n{MORE}{cited_left} more cited by the nodes closer to the root did not fit: "
                 f"`checkpoint.py read --project {label} --items <n,n,…>` prints named ones.")
    if missing:
        line += f"\nCited but not found: {', '.join(missing[:12])}" + (f", {MORE}{len(missing) - 12} more" if len(missing) > 12 else "")
    parts.append(line + ("\n" + "\n\n".join(cited_kept) if cited_kept else "\n(none)"))

    if passed_part:
        parts.append(passed_part)
    if written:
        line = f"{'=' * 8} Typed by the owner since the checkpoint ({written}); not yet filed in any node"
        if tail_left:
            line += f"\n{MORE}{tail_left} earlier one(s) did not fit: {SAID_DIR}/{written[:7]}.md from {written}."
        parts.append(line + ("\n" + "\n\n".join(tail_kept) if tail_kept else "\n(nothing)"))
    return "\n\n".join(parts)


# ------------------------------------------------------------------ at write time
def filed(ctx: Path, since: str | None, until: str | None = None) -> tuple[int, int, list[dict]]:
    """Of the owner's messages in (since, until]: how many, how many a node cites, and the
    ones none does."""
    said = [e for e in said_entries(ctx, since=since) if not until or e["stamp"] <= until]
    cites: list[str] = []
    for n in load(ctx).values():
        cites += said_cites(n["body"])
    loose = [e for e in said if not any(e["stamp"].startswith(c) for c in cites)]
    return len(said), len(said) - len(loose), loose


def sweep(ctx: Path, since: str | None, limit: int = 12) -> str:
    """The owner's messages since `since` that no node cites: the moment to file them."""
    since = since or datetime.now().strftime("%Y-%m-%d 00:00:00")
    total, cited, loose = filed(ctx, since)
    if not total:
        return ""
    out = [f"owner's messages since the previous checkpoint: {total}; cited by a node: {cited}."]
    if loose:
        out.append("Not cited by any node:")
        for e in loose[:limit]:
            first = re.sub(r"\s+", " ", e["text"])[:110]
            out.append(f"  said {e['stamp']}  {first}{MORE if len(e['text']) > 110 else ''}")
        if len(loose) > limit:
            out.append(f"  {MORE}{len(loose) - limit} more")
        out.append("If one of these is a standing statement (a decision, a constraint, a want that outlives "
                   "this session), put a line in the node it belongs to and cite it as shown. A yes, a go-ahead "
                   "or a question needs nothing.")
    return "\n".join(out)


def unfound_quotes(ctx: Path, cursor: list[str], ledger: dict[int, str]) -> list[str]:
    """Quotes in the cursor's nodes (and their ancestors) that are not in the message they cite."""
    nodes = load(ctx)
    ids: list[str] = []
    for c in cursor:
        ids += [i for i in path_to(nodes, c) if i not in ids]
    return grounding(ctx, nodes, ids, ledger)[1]


def stale(ctx: Path, cursor: list[str], since: str | None) -> list[str]:
    """Cursor nodes whose file has not changed since the previous checkpoint."""
    if not since:
        return []
    try:
        t0 = datetime.strptime(since, STAMP).timestamp()
    except ValueError:
        return []
    nodes = load(ctx)
    return [c for c in cursor if c in nodes and nodes[c]["path"].stat().st_mtime < t0]
