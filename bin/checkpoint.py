#!/usr/bin/env python3
"""checkpoint — append / trim / read working-context checkpoints in one process.

WHY A SCRIPT AND NOT A SEQUENCE OF AGENT TOOL CALLS
    Appending an entry, trimming to the last N, and snapshotting the entry to
    the timeline share one input and need no model decision between them: the body
    is already composed by the caller, "keep the last N" is a fixed rule, and the
    project name comes from the caller. Done as agent tool calls that is four
    full-context round trips (read, append, re-read, rewrite); done here it is
    one. The file work was never the cost — the turns were.

    Corollary worth knowing: a write performed here does NOT fire Claude Code's
    PostToolUse Write|Edit hooks, so `hooks/update-timeline.sh` would never see it.
    That is why `write` appends to the timeline itself rather than relying on the
    hook. The hook remains for checkpoints still written with the Write/Edit tools.

THE ---CHECKPOINT--- PARSER LIVES HERE AND NOWHERE ELSE
    It was previously reimplemented three times (python in update-timeline.sh, awk
    in pre-compact.sh, grep in session-start.sh). `hooks/update-timeline.sh` and
    the `vault_checkpoint` MCP tool in bin/vault-mcp.py both call in here now.

DOCUMENT SHAPE
    working-context.md is a preamble (frontmatter + prose the agent maintains by
    hand) followed by zero or more entries separated by a `---CHECKPOINT---` line.
    Trimming only ever drops entries; the preamble is never touched.

USAGE
    checkpoint.py write  --project NAME [--keep 5] [--no-timeline]   # body on stdin
                         [--node ID ...]     # tree mode (bin/tree.py): the cursor
    checkpoint.py read   --project NAME --node ID        # tree mode: rebuild another topic
    checkpoint.py read   --project NAME --items 23,32    # named pieces of the record
    checkpoint.py read   --project NAME [-n 1] [--headers]   # flags a dropped ledger
    checkpoint.py repair --project NAME                       # hand-edited file -> sound
    checkpoint.py list
    checkpoint.py timeline --file PATH        # snapshot PATH's last entry (hook path)
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import date
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
if str(BIN_DIR) not in sys.path:
    sys.path.append(str(BIN_DIR))

from vault import vault_root, _atomic_write_text  # root resolution + durable writes

SEP = "---CHECKPOINT---"
DEFAULT_KEEP = 5

# A separator counts only when it is the WHOLE line. Notes legitimately mention the
# marker in prose — projects/kahin-v1-internal/working-context.md documents the
# ordering convention with an inline `---CHECKPOINT---` — and a substring split there
# tears the hand-maintained preamble into bogus "entries" that trimming then deletes.
SEP_RE = re.compile(r"(?m)^---CHECKPOINT---[ \t]*\r?$")


# ------------------------------------------------------------------ locating files
def context_path(vault: Path, project: str | None) -> Path:
    """Per-project working context, or the agent-level fallback when unscoped."""
    if project:
        return vault / "projects" / project / "working-context.md"
    return vault / "agent" / "working-context.md"


def project_of(path: Path) -> str | None:
    parts = path.resolve().parts
    if "projects" in parts:
        i = parts.index("projects")
        if i + 1 < len(parts):
            return parts[i + 1]
    return None


def timeline_path(ctx: Path) -> Path:
    """The single-file timeline used before it was split: beside working-context.md
    for a project, else at vault root. No longer written to; kept as it is and still
    consulted by `repair` so an entry it already holds is not snapshotted again."""
    return ctx.parent / "timeline.md" if project_of(ctx) else vault_root() / "timeline.md"


# The timeline is split by SIZE, not by the calendar: a file is closed once it reaches this
# many characters and the next digest starts a new one, named by the day it starts. A busy
# week and a quiet season then give files of the same size (rtlgen's single file grew by
# 113k characters in one month and by 300 in another), and no file grows with the age of
# the project.
TIMELINE_SEGMENT = 20_000


def _segment_key(f: Path):
    m = re.match(r"(\d{4}-\d{2}(?:-\d{2})?)(?:-(\d+))?$", f.stem)
    return (m.group(1), int(m.group(2) or 0)) if m else (f.stem, 0)


def timeline_files(ctx: Path) -> list[Path]:
    """The split timeline's files, oldest first."""
    return sorted((ctx.parent / "timeline").glob("*.md"), key=_segment_key)


def timeline_segment(ctx: Path, today: str) -> Path:
    """The file a digest is appended to: the newest one while it is under
    TIMELINE_SEGMENT, else a new timeline/YYYY-MM-DD.md (-2, -3 … within one day)."""
    files = timeline_files(ctx)
    if files and files[-1].stat().st_size < TIMELINE_SEGMENT:
        return files[-1]
    d, k = ctx.parent / "timeline", 1
    while True:
        f = d / (f"{today}.md" if k == 1 else f"{today}-{k}.md")
        if not f.exists():
            return f
        k += 1


def timeline_seen(ctx: Path) -> str:
    """Every digest recorded so far: the split files plus the old single file."""
    files = timeline_files(ctx) + [timeline_path(ctx)]
    return "\n".join(f.read_text(encoding="utf-8") for f in files if f.is_file())


# ------------------------------------------------------------------ the parser
def split_document(text: str) -> tuple[str, list[str]]:
    """-> (preamble, entries). Entries are stripped and never empty.

    Splits only on a line that is exactly the separator; see SEP_RE.
    """
    parts = SEP_RE.split(text)
    if len(parts) == 1:
        return text, []
    return parts[0], [e.strip() for e in parts[1:] if e.strip()]


def join_document(preamble: str, entries: list[str]) -> str:
    parts = [preamble.rstrip()] if preamble.strip() else []
    parts += [f"{SEP}\n{e.strip()}" for e in entries]
    return "\n\n".join(parts) + "\n"


def entry_header(entry: str) -> str:
    for line in entry.splitlines():
        s = line.strip()
        if s.startswith("## Checkpoint"):
            return re.sub(r"^##\s*Checkpoint\s*[-—]*\s*", "", s)
    return "(no header)"


# ------------------------------------------------------------------ intent ledger
# The `### User Intent` ledger is the verbatim record of everything the user has
# specified. Progress can be re-derived from the repo; intent cannot be re-derived
# from anything, so it is the one section that must never fall out of the 5-entry
# buffer. Carrying it forward on every write makes the newest checkpoint
# self-sufficient, which is what lets the buffer stay small.
INTENT_HEADING = "### User Intent"
_INTENT_RE = re.compile(r"(?im)^###\s+User\s+Intent\b[^\n]*\n")


def intent_body(entry: str) -> str:
    """The ledger items from `entry`, without the heading. '' when absent."""
    m = _INTENT_RE.search(entry)
    if not m:
        return ""
    rest = entry[m.end():]
    nxt = re.search(r"(?m)^###\s", rest)
    return (rest[:nxt.start()] if nxt else rest).strip()


def carry_intent(body: str, entries: list[str]) -> str:
    """Splice the most recent prior ledger into `body`.

    Prior items always sort above the new ones, so the ledger stays chronological.
    When `body` has no ledger section at all we insert one ahead of its first
    `### ` heading — the ledger leads the entry by convention.
    """
    prior = ""
    for e in reversed(entries):
        prior = intent_body(e)
        if prior:
            break
    if not prior:
        return body

    m = _INTENT_RE.search(body)
    if m:
        new_items = intent_body(body)
        if prior in new_items:              # already carried by the caller
            return body
        merged = prior + ("\n" + new_items if new_items else "")
        rest = body[m.end():]
        nxt = re.search(r"(?m)^###\s", rest)
        tail = rest[nxt.start():] if nxt else ""
        return body[:m.end()] + merged + "\n\n" + tail

    nxt = re.search(r"(?m)^###\s", body)
    block = f"{INTENT_HEADING}\n{prior}\n\n"
    if nxt:
        return body[:nxt.start()] + block + body[nxt.start():]
    return body.rstrip() + "\n\n" + block.rstrip() + "\n"


# The intent record (ledger or pending buffer) is kept in the NEWEST entry only. It used
# to sit in every one of the 5 kept entries, so each file was five copies of one list:
# rtlgen 657k chars for a 128k record, flop-theory 340k for 66k (measured 2026-12-09).
CARRIED_NOTE = "(carried forward: the newest entry holds this record)"
STATE_BUDGET = 8_000


def strip_superseded(entries: list[str], delta: bool) -> list[str]:
    """Replace the intent record of every entry but the newest with CARRIED_NOTE.

    Only where the newest entry really holds it: a legacy ledger must appear verbatim in
    the newest one (otherwise it is a dropped ledger, and `ledger_gap` / `repair` need
    the old copy); a pending buffer is rebuilt by `carry_delta` on every write, so the
    older copies are always superseded.
    """
    if len(entries) < 2:
        return entries
    newest_ledger = intent_body(entries[-1])
    out = []
    for e in entries[:-1]:
        for rx, ok in ((_INTENT_RE, lambda body: bool(body) and body in newest_ledger),
                       (_DELTA_RE, lambda body: delta and bool(body))):
            m = rx.search(e)
            if not m:
                continue
            body = _section_body(e, rx)
            if body == CARRIED_NOTE or not ok(body):
                continue
            rest = e[m.end():]
            nxt = re.search(r"(?m)^###\s", rest)
            e = e[:m.end()] + CARRIED_NOTE + "\n\n" + (rest[nxt.start():] if nxt else "")
        out.append(e)
    return out + [entries[-1]]


def state_chars(body: str) -> int:
    """Size of an entry without its intent record: what the agent itself wrote as state."""
    n = len(body)
    for rx in (_INTENT_RE, _DELTA_RE):
        n -= len(_section_body(body, rx))
    return n


def ledger_gap(entries: list[str]) -> str:
    """Prior ledger items the newest entry failed to carry. '' when intact.

    A checkpoint appended by hand (a heredoc, an in-place patch) never passes
    through carry_intent(), so its ledger is whatever the writer typed — in the
    observed failure a one-line pointer to "items 1–48 in the earlier checkpoint".
    The next session reads only the newest entry and never follows the pointer.
    This walks the older entries and returns every ledger that is neither in the
    newest entry nor already covered by a later one, oldest first, so a reader can
    print the intent the writer dropped and a repair can splice it back in.
    """
    if len(entries) < 2:
        return ""
    newest = intent_body(entries[-1])
    missing: list[str] = []
    acc = newest
    for e in reversed(entries[:-1]):
        prior = intent_body(e)
        if prior and prior != CARRIED_NOTE and prior not in acc:
            missing.append(prior)
            acc += "\n" + prior
    return "\n".join(reversed(missing))


GAP_BANNER = ("LEDGER GAP — the newest checkpoint did not carry the User Intent ledger "
              "forward (it was written without `checkpoint.py write`). The dropped items, "
              "recovered from earlier checkpoints, follow and are still binding. "
              "`checkpoint.py repair --project <p>` splices them back into the file.")


# ------------------------------------------------------------------ intent note (delta mode)
# A project whose folder holds `intent.md` is in DELTA MODE. The intent note is the
# user's: approved statements of what they want, in their voice, with the source
# quote as provenance. The checkpoint then carries only an `### Intent delta` — what
# the user said since the last checkpoint that is not yet in the note — instead of
# the whole ledger. A delta item is `- dN [YYYY-MM-DD] draft statement — source: "quote"`;
# `write` assigns the dN ids. Once intent.md references dN the item is migrated and
# the next write drops it. The ledger that grew to 416 items / 303k chars on rtlgen
# (2026-10-20) is the reason this exists: intent that is never pruned cannot be read.
INTENT_NOTE = "intent.md"
DELTA_HEADING = "### Intent delta"
_DELTA_RE = re.compile(r"(?im)^###\s+Intent\s+delta\b[^\n]*(?:\n|$)")
_DELTA_ITEM_RE = re.compile(r"(?m)^-\s+(?=\S)")
_DELTA_ID_RE = re.compile(r"^d(\d+)\b")
_ID_REF_RE = re.compile(r"\bd(\d+)\b")
DELTA_EMPTY = "- (none pending)"


def intent_path(ctx: Path) -> Path:
    return ctx.parent / INTENT_NOTE


def delta_mode(ctx: Path) -> bool:
    return intent_path(ctx).exists()


def _section_body(entry: str, heading_re: re.Pattern) -> str:
    m = heading_re.search(entry)
    if not m:
        return ""
    rest = entry[m.end():]
    nxt = re.search(r"(?m)^###\s", rest)
    return (rest[:nxt.start()] if nxt else rest).strip()


def delta_body(entry: str) -> str:
    return _section_body(entry, _DELTA_RE)


def delta_items(section: str) -> list[str]:
    """Items of a delta section, each without its leading '- '. Continuation lines stay
    attached to their item. The '(none pending)' placeholder is not an item."""
    parts = _DELTA_ITEM_RE.split(section)
    items = [p.strip() for p in parts[1:] if p.strip()]
    return [i for i in items if not i.startswith("(none pending)")]


def item_id(item: str) -> int | None:
    m = _DELTA_ID_RE.match(item)
    return int(m.group(1)) if m else None


def referenced_ids(text: str) -> set[int]:
    return {int(x) for x in _ID_REF_RE.findall(text)}


def next_delta_id(entries: list[str], intent_text: str) -> int:
    used = referenced_ids(intent_text)
    for e in entries:
        for it in delta_items(delta_body(e)):
            i = item_id(it)
            if i is not None:
                used.add(i)
    return max(used, default=0) + 1


def item_text(item: str) -> str:
    """The item without its dN id — what identity is compared on, so a retried write
    (same body, ids not yet assigned) does not duplicate an item under a fresh id."""
    return _DELTA_ID_RE.sub("", item, count=1).strip()


def carry_delta(body: str, entries: list[str], intent_text: str) -> tuple[str, int, int]:
    """Delta-mode carry: prior pending items (not yet referenced by intent.md) are kept
    above the new ones; new items without an id get one. The delta section always
    ends up ahead of every other `### ` section. -> (body, carried, dropped)."""
    migrated = referenced_ids(intent_text)
    prior: list[str] = []
    for e in reversed(entries):
        sec = delta_body(e)
        if sec:
            prior = delta_items(sec)
            break
    pending = [it for it in prior if item_id(it) not in migrated]
    dropped = len(prior) - len(pending)

    m = _DELTA_RE.search(body)
    new_items = delta_items(_section_body(body, _DELTA_RE)) if m else []
    if m:                                   # lift the section out; it is re-inserted first
        rest = body[m.end():]
        nxt = re.search(r"(?m)^###\s", rest)
        body = body[:m.start()] + (rest[nxt.start():] if nxt else "")

    nid = next_delta_id(entries, intent_text)
    merged = list(pending)
    seen = {item_text(it) for it in pending}
    for it in new_items:
        key = item_text(it)
        if key in seen:
            continue
        seen.add(key)
        if item_id(it) is None:
            it = f"d{nid} {it}"
            nid += 1
        merged.append(it)
    block_items = "\n".join(f"- {it}" for it in merged) if merged else DELTA_EMPTY
    block = f"{DELTA_HEADING}\n{block_items}\n\n"

    nxt = re.search(r"(?m)^###\s", body)
    out = (body[:nxt.start()] + block + body[nxt.start():]) if nxt \
        else body.rstrip() + "\n\n" + block.rstrip() + "\n"
    return out, len(pending), dropped


DELTA_NOTE = ("Intent: {path} is the user's intent note (`## What this is` is printed at "
              "session start; `## Decided` / `## Open` are read when the task touches them). "
              "`### Intent delta` below lists what the user said since, not yet in the note: "
              "draft a statement in the user's voice, get their approval, then append it to "
              "its section of intent.md citing the dN and copy the quote to "
              "archive/intent-provenance.md. Never edit an existing line of intent.md.")

# Read budget: a ledger (`### User Intent`) or pending buffer (`### Intent delta`) beyond
# this many chars is cut to its newest items on read, and the whole result is held to it.
# It was 60k and applied to the legacy ledger only; Claude Code spills a text result over
# 50,000 characters to a file, so reads of 58–131k (flop-theory's ledger, rtlgen's buffer)
# still overflowed on every call and were read back in two or three more.
DEFAULT_BUDGET = 40_000
_LEDGER_ITEM_RE = re.compile(r"(?m)^(?=\d+\.\s)")


def ledger_items(ledger: str) -> list[str]:
    """Numbered items only. Text ahead of the first `N.` line is the ledger's preamble;
    `ledger_preamble` returns it."""
    parts = [p.strip() for p in _LEDGER_ITEM_RE.split(ledger) if p.strip()]
    return [p for p in parts if re.match(r"\d+\.\s", p)]


def ledger_preamble(ledger: str) -> str:
    m = re.search(r"(?m)^\d+\.\s", ledger)
    return ledger[:m.start()].strip() if m else ledger.strip()


def _cut_items(text: str, room: int) -> tuple[list[str], int]:
    """Newest numbered items of `text` that fit in `room` chars. -> (kept, total)."""
    items = ledger_items(text)
    kept: list[str] = []
    used = 0
    for it in reversed(items):
        if used + len(it) + 1 > max(room, 0):
            break
        kept.insert(0, it)
        used += len(it) + 1
    return kept, len(items)


def budget_ledger(entry: str, room: int, project: str | None) -> str:
    """Replace an oversized legacy ledger in `entry` with its newest items that fit in
    `room` chars, plus a line saying what was cut and how to migrate."""
    ledger = intent_body(entry)
    if not ledger or len(ledger) <= room:
        return entry
    kept, n_items = _cut_items(ledger, room)
    p = project or "<project>"
    note = (f"(ledger: {n_items} items, {len(ledger):,} chars — the newest {len(kept)} shown; "
            f"… {n_items - len(kept)} older ones are not. Do not read them all: look one up "
            f"with vault_semantic_search(note=\"{p}/working-context\", query=...). The ledger "
            f"has outgrown the checkpoint; `checkpoint.py migrate --project {p}` drafts the "
            f"record that replaces it.)")
    m = _INTENT_RE.search(entry)
    rest = entry[m.end():]
    nxt = re.search(r"(?m)^###\s", rest)
    tail = rest[nxt.start():] if nxt else ""
    return entry[:m.end()] + note + "\n" + "\n".join(kept) + "\n\n" + tail


def budget_delta(entry: str, room: int, ctx: Path) -> str:
    """Replace an oversized `### Intent delta` in `entry` with its newest items that fit
    in `room` chars, plus a line saying how many are not shown and where they are."""
    m = _DELTA_RE.search(entry)
    body = delta_body(entry)
    if not m or len(body) <= room:
        return entry
    items = delta_items(body)
    kept: list[str] = []
    used = 0
    for it in reversed(items):
        if used + len(it) + 3 > max(room, 0):
            break
        kept.insert(0, it)
        used += len(it) + 3
    p = project_of(ctx) or "<project>"
    note = (f"(pending intent: {len(items)} items, {len(body):,} chars — the newest {len(kept)} "
            f"shown; … {len(items) - len(kept)} older ones are not. Do not read them all: look "
            f"one up with vault_semantic_search(note=\"{p}/working-context\", query=...).)")
    rest = entry[m.end():]
    nxt = re.search(r"(?m)^###\s", rest)
    tail = rest[nxt.start():] if nxt else ""
    return entry[:m.end()] + note + "\n" + "\n".join("- " + k for k in kept) + "\n\n" + tail


# ------------------------------------------------------------------ tree mode
# A project whose folder holds a node tree (`tree/`, see bin/tree.py) is rebuilt by TOPIC:
# the checkpoint is a cursor (which nodes, what was in flight) and the read returns the
# nodes on the path, the owner's words they cite, and nothing that belongs to another
# topic. `write` stamps the cursor into the entry as two lines under its header.
_NODES_RE = re.compile(r"(?m)^\*\*Nodes:\*\*[ \t]*(.*)\n?")
_WRITTEN_RE = re.compile(r"(?m)^\*\*Written:\*\*[ \t]*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[ \t]*\n?")


def tree_mode(ctx: Path) -> bool:
    """A node tree in the project's vault folder, and no intent note. A project with
    `intent.md` keeps delta mode: the two claim the owner's standing statements with
    opposite procedures (approve-then-append there, record-unconfirmed here) and the
    combination is not designed yet, so it is not allowed to happen by accident."""
    import tree
    return bool(tree.load(ctx)) and not delta_mode(ctx)


def entry_cursor(entry: str) -> list[str]:
    m = _NODES_RE.search(entry)
    return [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []


def entry_written(entry: str) -> str | None:
    m = _WRITTEN_RE.search(entry)
    return m.group(1) if m else None


def written_stamps(entries: list[str]) -> list[str]:
    """The `**Written:**` time of every entry that has one, oldest first. An entry
    appended by hand has none; readers fall back to the newest that does, so "typed since
    the checkpoint" never silently disappears."""
    return [w for w in (entry_written(e) for e in entries) if w]


def without_intent(entry: str) -> str:
    """The entry minus its `### User Intent` section: what the agent wrote as state."""
    m = _INTENT_RE.search(entry)
    if not m:
        return entry
    rest = entry[m.end():]
    nxt = re.search(r"(?m)^###\s", rest)
    return entry[:m.start()] + (rest[nxt.start():] if nxt else "")


def ledger_map(entry: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for it in ledger_items(intent_body(entry)):
        out[int(re.match(r"\d+", it).group(0))] = it
    return out


def render_items(ctx: Path, entries: list[str], items: str, budget: int = DEFAULT_BUDGET) -> str:
    """Named pieces of the record: legacy item numbers and message-log times."""
    import tree
    stamps = tree.said_cites("said " + items.replace(",", ", said "))
    rest = items
    for s_ in stamps:
        rest = rest.replace(s_, " ")
    nums = tree.ledger_cites("ledger " + ", ".join(re.findall(r"\d+(?:\s*(?:to|–|-)\s*\d+)?", re.sub(r"said", " ", rest))))
    ledger = ledger_map(entries[-1])
    blocks, missing = tree.quotes(ctx, ledger, nums, stamps, whole_reply=True)
    names = [str(n) for n in nums if n in ledger] + [s_ for s_ in stamps if f"said {s_}" not in missing]
    kept, left = tree._fit(blocks, budget - 700)
    out = "\n\n".join(kept) if kept else "(nothing found)"
    if left:
        # First, not last: a caller that reads the items and not the closing line loses them.
        rest = names[len(kept):]
        out = (f"INCOMPLETE: {len(kept)} of {len(blocks)} shown; {left} did not fit in one result. Ask again for: "
               + ", ".join(rest[:60]) + (f", {tree.MORE}{len(rest) - 60} more" if len(rest) > 60 else "") + "\n\n" + out)
    if missing:
        out += "\n\nNot found: " + ", ".join(missing)
    return out


def render_read(ctx: Path, entries: list[str], n: int, budget: int = DEFAULT_BUDGET,
                node: str | None = None, items: str | None = None) -> str:
    """The text both `checkpoint.py read` and the vault_checkpoint MCP tool return.

    One renderer, so a defence added here protects every reader. Appends the
    dropped ledger when the newest entry lost it — the default n=1 read is exactly
    the case where a pointer-only ledger would otherwise pass unnoticed. In delta
    mode it points at intent.md instead. An oversized legacy ledger is cut to the
    budget rather than overflowing the tool result.
    """
    if items:
        return render_items(ctx, entries, items, budget or DEFAULT_BUDGET)
    if (n == 1 or node) and tree_mode(ctx):
        import tree
        newest = entries[-1]
        stamps = written_stamps(entries)
        # No entry has a write time on the first read after a project gets its tree: the
        # header promised "what the owner has typed since" and the section was silently
        # absent (flop-theory dry run, 2026-12-12). The day in the header is the best bound.
        day = None if stamps else re.match(r"\d{4}-\d{2}-\d{2}", entry_header(newest))
        return tree.render(ctx, label=project_of(ctx) or "agent", header=entry_header(newest),
                           state=without_intent(newest), ledger=ledger_map(newest),
                           cursor=entry_cursor(newest),
                           written=stamps[-1] if stamps else (f"{day.group(0)} 00:00:00" if day else None),
                           written_from_date=bool(day),
                           prev_written=stamps[-2] if len(stamps) > 1 else None,
                           node=node, budget=budget or DEFAULT_BUDGET)
    picked = list(entries[-n:] if n > 0 else entries)
    delta = delta_mode(ctx)
    head = []
    if delta:
        head.append(DELTA_NOTE.format(path=intent_path(ctx)) + "\n")
    head.append(f"# {ctx}  ({len(picked)} of {len(entries)} checkpoints, newest last)\n")
    gap = "" if delta else ledger_gap(entries)
    if budget and sum(len(e) for e in picked) + len(gap) > budget:
        # Older picked entries carry ledgers the newest one supersedes: drop those first.
        for i in range(len(picked) - 1):
            lg = intent_body(picked[i])
            if lg:
                m = _INTENT_RE.search(picked[i])
                rest = picked[i][m.end():]
                nxt = re.search(r"(?m)^###\s", rest)
                picked[i] = (picked[i][:m.end()] + "(ledger omitted: superseded by the newest entry's)\n\n"
                             + (rest[nxt.start():] if nxt else ""))
        rest = sum(len(e) for e in picked[:-1])
        newest = picked[-1]
        room = budget - rest - (len(newest) - len(intent_body(newest))) - 600
        if gap:
            gap_room = min(len(gap), room // 2)
            kept, n_items = _cut_items(gap, gap_room)
            if len(kept) < n_items:
                gap = (f"(recovered ledger: {n_items} items, {len(gap):,} chars — the newest "
                       f"{len(kept)} shown; `checkpoint.py repair --project {project_of(ctx) or '<project>'}` "
                       f"splices the full ledger back, `read --ledger` prints it.)\n" + "\n".join(kept))
            room -= len(gap) + 200
        picked[-1] = budget_ledger(newest, room, project_of(ctx))
        # Delta mode: every entry carries the pending buffer forward, so older entries'
        # copies are superseded; the newest keeps its newest items that fit.
        for i in range(len(picked) - 1):
            m = _DELTA_RE.search(picked[i])
            if m and delta_body(picked[i]):
                rest_i = picked[i][m.end():]
                nxt = re.search(r"(?m)^###\s", rest_i)
                picked[i] = (picked[i][:m.end()] + "(pending intent omitted: carried in the newest entry)\n\n"
                             + (rest_i[nxt.start():] if nxt else ""))
        older = sum(len(e) for e in picked[:-1])
        newest = picked[-1]
        fixed = older + (len(newest) - len(delta_body(newest))) + sum(len(h) for h in head)
        picked[-1] = budget_delta(newest, budget - fixed - 800, ctx)
    out = head + [f"\n\n{SEP}\n\n".join(picked)]
    if gap:
        out.append(f"\n\n{'=' * 8} {GAP_BANNER}\n\n{INTENT_HEADING} (recovered)\n{gap}")
    text = "\n".join(out)
    if budget and len(text) > budget:
        # Still too long (many entries, or long sections that are not intent): keep the
        # END, where the newest entry is, cut at a line start, and say what is missing.
        keep = text[-(budget - 400):]
        keep = keep[keep.find("\n") + 1:]
        text = (f"… [{len(text) - len(keep):,} of {len(text):,} chars not shown: the read was cut to "
                f"fit one result, keeping the newest entry. Ask for fewer checkpoints (n=1).]\n" + keep)
    return text


# ------------------------------------------------------------------ repair
_HEADER_RE = re.compile(r"^##\s*Checkpoint\b")


def repair_document(text: str, delta: bool = False) -> tuple[str, list[str]]:
    """Make a hand-edited working-context parse and carry the way `write` would.

    Two defects, both from appending to the file instead of piping to `write`:
      * a `## Checkpoint` header with no `---CHECKPOINT---` line above it — the
        parser folds it into the previous record under a stale title;
      * a newest entry whose ledger dropped items the earlier entries hold
        (legacy mode only; in delta mode intent.md is the record).
    Returns (repaired_text, notes); notes is empty when nothing needed doing.
    """
    notes: list[str] = []
    lines = text.split("\n")
    out: list[str] = []
    for line in lines:
        if _HEADER_RE.match(line):
            j = len(out)
            while j > 0 and out[j - 1].strip() in ("", "---"):
                j -= 1
            has_sep = j > 0 and SEP_RE.match(out[j - 1]) is not None
            if not has_sep:
                del out[j:]                      # stray blank / markdown-HR padding
                out += ["", SEP]
                notes.append(f"separator inserted before: {line.strip()[:70]}")
        out.append(line)
    text = "\n".join(out)

    preamble, entries = split_document(text)
    if entries:
        gap = "" if delta else ledger_gap(entries)
        if gap:
            newest = entries[-1]
            m = _INTENT_RE.search(newest)
            if m:
                newest = newest[:m.end()] + gap + "\n" + newest[m.end():]
            else:
                nxt = re.search(r"(?m)^###\s", newest)
                block = f"{INTENT_HEADING}\n{gap}\n\n"
                newest = (newest[:nxt.start()] + block + newest[nxt.start():]) if nxt \
                    else newest.rstrip() + "\n\n" + block.rstrip() + "\n"
            entries[-1] = newest
            notes.append(f"ledger carried into: {entry_header(newest)[:70]}")
        text = join_document(preamble, entries)
    return text, notes


# ------------------------------------------------------------------ timeline digest
def timeline_lines(entry: str) -> tuple[str, str]:
    """Compress one entry to the 2-line timeline form.

    Ported verbatim in behavior from the inline python that used to live in
    hooks/update-timeline.sh, so existing timeline.md files stay format-stable.
    Line 1 = header + goal. Line 2 = progress / bugs / decisions / open items.
    """
    header, goal_parts = "", []
    progress_lines: list[str] = []
    bugs: list[str] = []
    decisions: list[str] = []
    opens: list[str] = []
    section = None

    for line in entry.splitlines():
        s = line.strip()

        if s.startswith("## Checkpoint"):
            header = s.lstrip("# ").strip()
            continue

        if s.startswith("### Current Goal"):
            section = "goal"; continue
        elif s.startswith("### Plan"):
            section = "plan"; continue
        elif s.startswith("### Progress") or s.startswith("### VCS Result"):
            section = "progress"; continue
        elif s.startswith("### Bug") or s.startswith("### Key Fix") or s.startswith("### Root Cause"):
            section = "bugs"; continue
        elif s.startswith("### Key Decision"):
            section = "decisions"; continue
        elif s.startswith("### Active File"):
            section = "files"; continue
        elif s.startswith("### Open") or s.startswith("### Blocked"):
            section = "open"; continue
        elif s.startswith("### "):
            section = None; continue

        if section == "goal" and s:
            if s.startswith("Then:"):
                goal_parts.append("then: " + s[5:].strip().strip('"')[:80])
            elif len(goal_parts) == 0:
                goal_parts.append(s.strip('"')[:200])

        if section == "progress" and s:
            if s.startswith("- [x]") or s.startswith("|"):
                progress_lines.append(s[:120])
            elif s.startswith(("1. [x]", "2. [x]", "3. [x]")):
                progress_lines.append(s[:120])
            elif s.startswith("- [ ]"):
                opens.append(s[5:].strip()[:80])
            elif s.startswith(("All ", "MAX_", "Sim time", "Average", "Result")):
                progress_lines.append(s[:120])

        if section == "bugs" and s:
            if s.startswith("- **") or s.startswith("1. **") or s.startswith("* **"):
                bugs.append(s.lstrip("*- 0123456789.").strip("**").split("**")[0][:80])
            elif s.startswith("- ") and "**" in s:
                bugs.append(s.lstrip("- ").split("**")[0][:80])

        if section == "decisions" and s and s.startswith("- **"):
            decisions.append(s.lstrip("- ").strip("**").split("**")[0][:80])

        if section == "open" and s:
            if s.startswith("- [ ]"):
                opens.append(s[5:].strip()[:80])
            elif s.startswith("- "):
                opens.append(s.lstrip("- ").strip("**").split("**")[0][:80])

    line1 = header + (" | " + goal_parts[0] if goal_parts else "")

    details: list[str] = []
    for p in progress_lines[:2]:
        clean = p.replace("- [x] ", "").replace("| ", " ").replace(" |", "").strip()
        if clean:
            details.append(clean[:100])
    for b in bugs[:2]:
        details.append("BUG: " + b)
    if decisions and len(details) < 3:
        details.append("DECISION: " + decisions[0])
    if opens:
        details.append("left: " + "; ".join(o[:60] for o in opens[:3]))

    return line1, (" | ".join(details) if details else "(no notable details)")


# ------------------------------------------------------------------ what the trial counts
# Whether rebuilding by topic works is judged on three things, counted where they happen
# and kept in the timeline (one `tree:` suffix per checkpoint, one MISS line per incident):
#   said / cited       the owner's messages since the previous checkpoint, and how many a
#                      node cited when this one was written (before the writer saw the list);
#   prev_said / prev_cited   the same for the interval before, counted NOW: what the writer
#                      of the previous checkpoint filed after being shown its list;
#   untouched          named nodes whose file did not change since the previous checkpoint;
#   MISS               `checkpoint.py miss`: a rebuild lacked something the owner had to restate.
_TRIAL_RE = re.compile(r"tree: nodes=(\S*) said=(\d+) cited=(\d+) prev_said=(\d+) prev_cited=(\d+) untouched=(\d+)")


def trial_counts(ctx: Path, cursor: list[str], stamps: list[str], untouched: list[str]) -> str:
    import tree
    prev = stamps[-1] if stamps else None
    said, cited, _ = tree.filed(ctx, prev) if prev else (0, 0, [])
    psaid, pcited, _ = tree.filed(ctx, stamps[-2], prev) if len(stamps) > 1 else (0, 0, [])
    return (f"tree: nodes={','.join(cursor)} said={said} cited={cited} "
            f"prev_said={psaid} prev_cited={pcited} untouched={len(untouched)}")


def append_timeline(ctx: Path, entry: str, stamp: str | None = None, extra: str = "") -> Path:
    """Append the 2-line digest of `entry` to the current timeline file beside `ctx`."""
    project = project_of(ctx)
    today = date.today().isoformat()
    stamp = stamp or f"{today} {time.strftime('%H:%M')}"
    tl = timeline_segment(ctx, today)

    if not tl.exists():
        tl.parent.mkdir(parents=True, exist_ok=True)
        fm = [
            "---", f"date: {today}", "tags: [agent_util, timeline]",
            "type: log", "status: active",
        ]
        if project:                       # genuine project logs carry project:
            fm.append(f"project: {project}")
        fm += [
            "---", "",
            f"# Project Timeline, from {today}", "",
            "Permanent record of working-context checkpoints. Append-only — never edited. A new",
            f"file starts when this one reaches {TIMELINE_SEGMENT:,} characters; earlier and later ones are",
            "the sibling files" + (", and what came before the split is `../timeline.md`."
                                   if timeline_path(ctx).is_file() else "."),
            "",
        ]
        _atomic_write_text(tl, "\n".join(fm))

    text = tl.read_text(encoding="utf-8")
    add = ""
    if f"## {today}" not in text:
        add += f"\n## {today}\n"
    line1, line2 = timeline_lines(entry)
    add += f"- {stamp}\n  {line1}\n  {line2}" + (f" | {extra}" if extra else "") + "\n"
    _atomic_write_text(tl, text.rstrip("\n") + "\n" + add)
    return tl


# ------------------------------------------------------------------ commands
NEW_CONTEXT = """---
date: {today}
tags: [working-context]
type: mission
status: active
{project_line}---

# {title} — Working Context

Checkpoints follow, newest last. Written by `bin/checkpoint.py`, which keeps the
last {keep}; the files in `timeline/` keep every one permanently.
"""


def cmd_write(args) -> int:
    body = sys.stdin.read().strip()
    if not body:
        print("checkpoint: refusing to write an empty entry (body comes from stdin)",
              file=sys.stderr)
        return 2

    ctx = context_path(vault_root(), args.project)
    if ctx.exists():
        preamble, entries = split_document(ctx.read_text(encoding="utf-8"))
    else:
        ctx.parent.mkdir(parents=True, exist_ok=True)
        name = args.project or "agent"
        preamble = NEW_CONTEXT.format(
            today=date.today().isoformat(),
            project_line=f"project: {args.project}\n" if args.project else "",
            title=name, keep=args.keep,
        )
        entries = []

    if not body.lstrip().startswith("## Checkpoint"):
        body = (f"## Checkpoint — {date.today().isoformat()} "
                f"{time.strftime('%H:%M')}\n\n{body}")

    # Tree mode: the entry is a cursor. It must name the node(s) the work was in, and is
    # stamped with the time, which is what "typed since the checkpoint" is measured from.
    in_tree = tree_mode(ctx)
    stamps = written_stamps(entries)
    prev_written = stamps[-1] if stamps else None
    cursor: list[str] = []
    if in_tree:
        import tree
        nodes = tree.load(ctx)
        cursor = [x.strip() for a in (getattr(args, "node", None) or []) for x in a.split(",") if x.strip()] \
            or entry_cursor(body)
        bad = [c for c in cursor if c not in nodes]
        if not cursor or bad:
            print("checkpoint: NOT written. This project is rebuilt by topic from its node tree, so "
                  "the checkpoint has to name the node(s) you were working in: add `--node <id>` "
                  "(repeat it for more than one)." + (f" Not a node: {', '.join(bad)}." if bad else "")
                  + f" Nodes: {tree.menu(nodes)}.", file=sys.stderr)
            return 2
        body = _WRITTEN_RE.sub("", _NODES_RE.sub("", body)).lstrip()
        first, _, rest_body = body.partition("\n")
        body = (f"{first}\n\n**Nodes:** {', '.join(cursor)}\n"
                f"**Written:** {date.today().isoformat()} {time.strftime('%H:%M:%S')}\n\n{rest_body.lstrip()}")

    # The state an entry adds is capped where it is written. A checkpoint says where the
    # work stopped and points at the notes and files that hold the rest; a long one is
    # read in full by every later session.
    if state_chars(body) > STATE_BUDGET:
        print(f"checkpoint: NOT written. The entry's own sections (everything but the intent "
              f"record) are {state_chars(body):,} chars; the cap is {STATE_BUDGET:,}. Say less: "
              f"name the note, file or command that holds a detail instead of restating it, "
              f"and keep any list of what to read to pointers.", file=sys.stderr)
        return 2

    if delta_mode(ctx):
        intent_text = intent_path(ctx).read_text(encoding="utf-8")
        body, carried_n, dropped_n = carry_delta(body, entries, intent_text)
        print(f"delta mode ({intent_path(ctx).name}): {carried_n} pending item(s) carried"
              + (f", {dropped_n} migrated into intent.md and dropped" if dropped_n else ""))
        if _INTENT_RE.search(body):
            print("note: `### User Intent` is the legacy ledger and is not carried in delta "
                  "mode; new intent belongs under `### Intent delta`.")
    elif not getattr(args, "no_carry", False):
        carried = carry_intent(body, entries)
        if carried != body:
            print("intent ledger carried forward from the previous checkpoint")
            body = carried

    entries.append(body)
    dropped = max(0, len(entries) - args.keep)
    entries = entries[-args.keep:]
    if not getattr(args, "no_carry", False):
        entries = strip_superseded(entries, delta_mode(ctx))

    _atomic_write_text(ctx, join_document(preamble, entries))
    print(f"checkpoint written: {ctx}  ({len(entries)} kept"
          + (f", {dropped} trimmed" if dropped else "") + ")")

    untouched = tree.stale(ctx, cursor, prev_written) if in_tree else []
    if not args.no_timeline:
        print(f"timeline updated:   {append_timeline(ctx, body, extra=trial_counts(ctx, cursor, stamps, untouched) if in_tree else '')}")
    if in_tree:
        # Checked here, where the agent reads the output anyway: a topic's state belongs in
        # its node (overwritten there), and a standing statement of the owner's in a node.
        for c in untouched:
            print(f"note: {tree.TREE_DIR}/{c}.md has not changed since the previous checkpoint. A topic's "
                  f"state goes in its node's State section, where the next rebuild of that topic "
                  f"finds it; this entry should hold only what is in flight.")
        swept = tree.sweep(ctx, prev_written)
        if swept:
            print(swept)
        roots = [n["id"] for n in nodes.values() if tree.is_root(n, nodes)]
        if len(roots) > 1:
            print(f"MORE THAN ONE ROOT in the tree: {', '.join(roots[:8])}. A node without a `parent:` that "
                  f"names another node is read as a root and rebuilt without the real root's lines; "
                  f"give each of these its parent.")
        for o in tree.oversize(nodes)[:8]:
            print(f"OVER BUDGET: {o}. Split it: move a group of its open items into a child node "
                  f"(`parent:` set to it) and leave one line pointing at the child.")
        loose_q = tree.unchecked_quotes(ctx, cursor)
        if loose_q:
            print(f"{len(loose_q)} quoted passage(s) given as the owner's stand in a block that cites nothing, so "
                  f"nothing checked them; add the citation (`said <time>` or `ledger <n>`) where there is one:")
            for q in loose_q[:5]:
                print(f"  {q}")
            if len(loose_q) > 5:
                print(f"  {tree.MORE}{len(loose_q) - 5} more")
        for b in tree.bad_needs(ctx, cursor)[:8]:
            print(f"NEEDS A NODE THAT DOES NOT EXIST: {b}. `needs:` takes node ids (file names without "
                  f".md); a rebuild prints what is settled in each, so a wrong id is context that never arrives.")
        for u in tree.unfound_quotes(ctx, cursor, ledger_map(entries[-1]))[:8]:
            print(f"QUOTE NOT FOUND in what it is cited from: {u}. In a node line that cites the owner, "
                  f"double quotation marks are for words the cited source contains; fix the quote or the citation.")
    # A checkpoint is the natural moment to reflect, and the agent reads this output
    # anyway: the reminder costs no extra turn here (it used to ride on a Stop hook,
    # which did). Sessions that write to the vault only through the shell never trip
    # the vault-write hook, so this is the one place they hear it.
    reminder = BIN_DIR.parent / "hooks" / "reflect-reminder.txt"
    if reminder.is_file():
        print("\n" + reminder.read_text(encoding="utf-8").rstrip())
    return 0


def cmd_read(args) -> int:
    ctx = context_path(vault_root(), args.project)
    if not ctx.exists():
        print(f"checkpoint: no working context at {ctx}", file=sys.stderr)
        return 1

    _, entries = split_document(ctx.read_text(encoding="utf-8"))
    if not entries:
        print(f"checkpoint: {ctx} has no checkpoints yet", file=sys.stderr)
        return 1

    picked = entries[-args.n:] if args.n > 0 else entries
    if args.headers:
        for e in picked:
            print(entry_header(e))
        return 0
    if getattr(args, "ledger", False):
        print(intent_body(entries[-1]) or "(no User Intent ledger in the newest checkpoint)")
        return 0

    print(render_read(ctx, entries, args.n, budget=getattr(args, "budget", DEFAULT_BUDGET),
                      node=getattr(args, "node", None), items=getattr(args, "items", None)))
    return 0


MIGRATE_HEADER = """---
date: {today}
tags: [agent_util, intent, migration]
type: log
status: active
project: {project}
---

# {project} — intent note draft from the checkpoint ledger ({today})

Mechanical extract of the `### User Intent` ledger in the newest checkpoint: {count} items,
every quote verbatim. This file is the AUDIT TRAIL of the migration, not what the user reads:
the agent reads the whole ledger and writes a consolidated proposal in the intent note's shape
(see the checkpoint skill, "The shape of the note"), the user edits that proposal in place,
and the agent fills each block below with the statement that absorbed it (`statement: → c4`)
or `tag: transient — <reason>` so every item is accounted for. When the user approves,
`projects/{project}/intent.md` is written and this file moves to
`projects/{project}/archive/intent-provenance.md` as the permanent quote record. Until the
note exists the project stays in ledger mode.

Related: [[{project}/working-context]], [[2026-10-20-stack-usage-audit]].

"""


def cmd_migrate(args) -> int:
    """Draft the intent note from a legacy ledger. Writes a review draft to inbox/;
    never writes intent.md itself — that needs the user's approval of each statement."""
    vault = vault_root()
    ctx = context_path(vault, args.project)
    if not ctx.exists():
        print(f"checkpoint: no working context at {ctx}", file=sys.stderr)
        return 1
    if delta_mode(ctx) and not args.force:
        print(f"checkpoint: {intent_path(ctx)} already exists; the project is in delta mode "
              f"(--force to draft anyway)", file=sys.stderr)
        return 1
    _, entries = split_document(ctx.read_text(encoding="utf-8"))
    ledger = intent_body(entries[-1]) if entries else ""
    if not ledger:
        print("checkpoint: the newest checkpoint has no `### User Intent` ledger", file=sys.stderr)
        return 1
    items = ledger_items(ledger)
    today = date.today().isoformat()
    name = args.project or "agent"
    out = Path(args.out) if args.out else vault / "inbox" / f"{today}-{name}-intent-draft.md"
    blocks = [MIGRATE_HEADER.format(today=today, project=name, count=len(items))]
    pre = ledger_preamble(ledger)
    if pre:
        blocks.append("### preamble of the ledger (not an item)\n"
                      + "\n".join("> " + ln.strip() for ln in pre.splitlines()) + "\n")
    for it in items:
        m = re.match(r"(\d+)\.\s*(?:\[([^\]]*)\]\s*)?(.*)", it, re.S)
        num, when, text = (m.group(1), m.group(2) or "", m.group(3)) if m else ("?", "", it)
        quoted = "\n".join("> " + ln.strip() for ln in text.strip().splitlines())
        blocks.append(f"### ledger {num}" + (f" [{when}]" if when else "") + "\n"
                      f"{quoted}\n- statement: \n- tag: \n- topic: \n")
    out.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(out, "\n".join(blocks))
    print(f"intent draft written: {out}  ({len(items)} ledger items, {len(ledger):,} chars)")
    return 0


def cmd_list(args) -> int:
    vault = vault_root()
    found = False
    for ctx in sorted(vault.glob("projects/*/working-context.md")) + \
            [vault / "agent" / "working-context.md"]:
        if not ctx.exists():
            continue
        _, entries = split_document(ctx.read_text(encoding="utf-8"))
        label = project_of(ctx) or "agent"
        for e in entries:
            print(f"  {label}: {entry_header(e)}")
            found = True
    return 0 if found else 1


def cmd_timeline(args) -> int:
    """Hook path: snapshot the last entry of an already-written file."""
    ctx = Path(args.file)
    if not ctx.exists():
        return 0
    _, entries = split_document(ctx.read_text(encoding="utf-8"))
    if not entries:
        return 0
    # Every Write/Edit of the file lands here, also an edit of its preamble: a digest
    # already in the timeline is not appended again.
    h = entry_header(entries[-1])
    if h != "(no header)" and h in timeline_seen(ctx):
        return 0
    append_timeline(ctx, entries[-1])
    return 0


def cmd_miss(args) -> int:
    """Record that a rebuild lacked something the owner had to restate."""
    ctx = context_path(vault_root(), args.project)
    if not ctx.exists():
        print(f"checkpoint: no working context at {ctx}", file=sys.stderr)
        return 1
    what = re.sub(r"\s+", " ", " ".join(args.what)).strip()[:300]
    today = date.today().isoformat()
    tl = timeline_segment(ctx, today)
    if not tl.exists():
        print("checkpoint: no timeline yet; write a checkpoint first", file=sys.stderr)
        return 1
    text = tl.read_text(encoding="utf-8")
    add = ("" if f"## {today}" in text else f"\n## {today}\n") + \
        f"- {today} {time.strftime('%H:%M')}\n  MISS ({args.node or 'no node'}): {what}\n"
    _atomic_write_text(tl, text.rstrip("\n") + "\n" + add)
    print(f"recorded in {tl}")
    return 0


def cmd_trial(args) -> int:
    """Totals of what the tree trial counts, from the timeline."""
    ctx = context_path(vault_root(), args.project)
    text = "\n".join(f.read_text(encoding="utf-8") for f in timeline_files(ctx))
    rows = [tuple(m.groups()) for m in _TRIAL_RE.finditer(text)]
    misses = re.findall(r"(?m)^  MISS \(([^)]*)\): (.*)$", text)
    if not rows and not misses:
        print("no tree checkpoints recorded yet")
        return 0
    said = sum(int(r[1]) for r in rows)
    cited = sum(int(r[2]) for r in rows)
    psaid = sum(int(r[3]) for r in rows)
    pcited = sum(int(r[4]) for r in rows)
    print(f"tree checkpoints: {len(rows)}")
    print(f"owner's messages between checkpoints: {said}; already cited by a node when the checkpoint was written: {cited}")
    print(f"counted again at the following checkpoint: {pcited} of {psaid} cited (what was filed after the writer saw the list)")
    print(f"checkpoints naming a node that had not changed: {sum(1 for r in rows if int(r[5]))} (nodes: {sum(int(r[5]) for r in rows)})")
    print(f"rebuilds that lacked something (MISS): {len(misses)}")
    for node, what in misses[-20:]:
        print(f"  - {node}: {what}")
    return 0


def cmd_unconfirmed(args) -> int:
    """The standing lines the owner has not read, as one numbered list (tree projects)."""
    import tree
    ctx = context_path(vault_root(), args.project)
    nodes = tree.load(ctx)
    if not nodes:
        print(f"checkpoint: {args.project or 'agent'} has no node tree", file=sys.stderr)
        return 1
    only = [x.strip() for x in (args.node or "").split(",") if x.strip()] or None
    rows = tree.unconfirmed(nodes, only)
    page = tree.review_page(project_of(ctx) or "agent", nodes, rows, date.today().isoformat())
    if args.page:
        out = ctx.parent / tree.REVIEW_PAGE
        _atomic_write_text(out, page)
        print(f"{len(rows)} unconfirmed line(s), list {tree.list_token(rows)}: {out}")
    else:
        print(page.split("---\n", 2)[2].lstrip())
    return 0


def cmd_confirm(args) -> int:
    """Clear the mark on the lines of one printed list, on the owner's word."""
    import tree
    ctx = context_path(vault_root(), args.project)
    nodes = tree.load(ctx)
    only = [x.strip() for x in (args.node or "").split(",") if x.strip()] or None
    rows = tree.unconfirmed(nodes, only)
    if tree.list_token(rows) != args.list:
        print(f"confirm: NOTHING changed. The unconfirmed lines are not the ones of list {args.list} "
              f"(now {tree.list_token(rows)}, {len(rows)} line(s)): a node was edited since it was printed. "
              f"Print the list again and show it to the owner; only lines they were shown are confirmed.",
              file=sys.stderr)
        return 2
    keep = {int(x) for x in re.findall(r"\d+", args.except_ or "")}
    bad = sorted(k for k in keep if not 1 <= k <= len(rows))
    if bad:
        print(f"confirm: NOTHING changed. Not in the list of {len(rows)}: {', '.join(map(str, bad))}.", file=sys.stderr)
        return 2
    done = tree.confirm(nodes, rows, keep)
    print(f"confirmed {done} line(s)" + (f"; {len(keep)} left marked" if keep else ""))
    page = ctx.parent / tree.REVIEW_PAGE
    if page.exists():
        nodes = tree.load(ctx)
        _atomic_write_text(page, tree.review_page(project_of(ctx) or "agent", nodes, tree.unconfirmed(nodes),
                                                  date.today().isoformat()))
    return 0


def cmd_repair(args) -> int:
    """Fix a working-context edited by hand: separators, dropped ledger, timeline, trim.

    Wired to the PostToolUse hook on Bash so a `cat >>` or in-place patch of
    working-context.md is normalised immediately, without the agent knowing to.
    Prints one line per fix; silent (exit 0) when the file was already sound.
    """
    ctx = context_path(vault_root(), args.project)
    if not ctx.exists():
        return 0
    text = ctx.read_text(encoding="utf-8")
    fixed, notes = repair_document(text, delta=delta_mode(ctx))
    preamble, entries = split_document(fixed)

    if entries and not args.no_timeline:
        seen = timeline_seen(ctx)
        for e in entries:
            h = entry_header(e)
            if h != "(no header)" and h not in seen:
                append_timeline(ctx, e)
                notes.append(f"timeline snapshot added: {h[:70]}")
    dropped = max(0, len(entries) - args.keep)
    if dropped:
        entries = entries[-args.keep:]
        notes.append(f"trimmed {dropped} oldest entr{'y' if dropped == 1 else 'ies'} (keep {args.keep})")
        fixed = join_document(preamble, entries)

    if fixed != text:
        _atomic_write_text(ctx, fixed)
    for n in notes:
        print(f"checkpoint repair: {n}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="checkpoint", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("write", help="append an entry (body on stdin), trim, snapshot")
    w.add_argument("--project", help="vault project name; omit for agent/working-context.md")
    w.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    w.add_argument("--no-timeline", action="store_true")
    w.add_argument("--no-carry", action="store_true",
                   help="do not carry the previous checkpoint's User Intent ledger "
                        "forward (only when deliberately rewriting it in full)")
    w.add_argument("--node", action="append",
                   help="tree mode: the node(s) this checkpoint was written in (repeatable)")
    w.set_defaults(fn=cmd_write)

    r = sub.add_parser("read", help="print the last N checkpoints verbatim")
    r.add_argument("--project")
    r.add_argument("-n", type=int, default=1, help="how many, newest last (0 = all)")
    r.add_argument("--headers", action="store_true", help="headers only, one per line")
    r.add_argument("--ledger", action="store_true",
                   help="print the newest checkpoint's full legacy User Intent ledger only")
    r.add_argument("--budget", type=int, default=DEFAULT_BUDGET,
                   help=f"chars; an oversized legacy ledger is cut to fit (default {DEFAULT_BUDGET}, 0 = no cut)")
    r.add_argument("--node", help="tree mode: rebuild this topic instead of the checkpoint's "
                                  "(several ids separated by commas share one path)")
    r.add_argument("--items", help="named pieces of the record only, e.g. '23, 32-34, 2026-12-09 15:44'")
    r.set_defaults(fn=cmd_read)

    mg = sub.add_parser("migrate", help="draft projects/<p>/intent.md from the legacy ledger "
                        "(writes a review draft to inbox/, never intent.md itself)")
    mg.add_argument("--project")
    mg.add_argument("--out", help="draft path (default inbox/<date>-<project>-intent-draft.md)")
    mg.add_argument("--force", action="store_true", help="draft even if intent.md exists")
    mg.set_defaults(fn=cmd_migrate)

    l = sub.add_parser("list", help="one line per checkpoint across all projects")
    l.set_defaults(fn=cmd_list)

    rp = sub.add_parser("repair", help="normalise a hand-edited working-context "
                        "(separators, dropped ledger, timeline, trim)")
    rp.add_argument("--project")
    rp.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    rp.add_argument("--no-timeline", action="store_true")
    rp.set_defaults(fn=cmd_repair)

    ms = sub.add_parser("miss", help="tree trial: a rebuild lacked something the owner had to restate")
    ms.add_argument("--project")
    ms.add_argument("--node", help="the topic that was being rebuilt")
    ms.add_argument("what", nargs="+", help="what was missing, in a sentence")
    ms.set_defaults(fn=cmd_miss)

    tr = sub.add_parser("trial", help="tree trial: totals of filing, untouched nodes and misses")
    tr.add_argument("--project")
    tr.set_defaults(fn=cmd_trial)

    un = sub.add_parser("unconfirmed", help="tree: the standing lines the owner has not read, as one numbered list")
    un.add_argument("--project")
    un.add_argument("--node", help="only these nodes (comma-separated)")
    un.add_argument("--page", action="store_true", help="write the list to projects/<p>/unconfirmed.md for reading in Obsidian")
    un.set_defaults(fn=cmd_unconfirmed)

    cf = sub.add_parser("confirm", help="tree: clear the mark on the lines of one printed list, on the owner's word")
    cf.add_argument("--project")
    cf.add_argument("--node", help="the same --node the list was printed with")
    cf.add_argument("--list", required=True, help="the list id `unconfirmed` printed")
    cf.add_argument("--except", dest="except_", help="numbers of the list to leave marked, e.g. '3, 17'")
    cf.set_defaults(fn=cmd_confirm)

    t = sub.add_parser("timeline", help="snapshot a written file's last entry")
    t.add_argument("--file", required=True)
    t.set_defaults(fn=cmd_timeline)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
