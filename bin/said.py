#!/usr/bin/env python3
"""said.py — the log of what the owner typed, written by a hook, never by an agent.

Why it exists. Every earlier record of the owner's words was written by an agent and
carried from checkpoint to checkpoint: a verbatim ledger (bulky), a hand-edited intent
note (tedious), a pending buffer (321 items in rtlgen). All of them grew in files that
agents read. This log is the one thing allowed to grow without bound (the owner's rule,
2026-12-09), because nothing loads it: it is appended mechanically, split by month, and
only ever searched or cited by date. A node or note that states what the owner wants
points here for the words; it does not copy them.

  said.py capture              UserPromptSubmit hook: stdin is the hook JSON
  said.py backfill [--project P]   one-off: fill the log from the Claude Code transcripts

Two files per month, both written here and by nothing else:

  projects/<p>/said/YYYY-MM.md           the owner's messages, verbatim, and only those
  projects/<p>/said/replies/YYYY-MM.md   the assistant message each one answers, in full,
                                         under the same time heading

(agent/said/ when the working directory maps to no project.) A reply like "1. yes 2. no"
means nothing without the question, so the answered message is kept; it is kept apart and
whole because, measured over 583 owner messages on 2026-12-09, the answered messages were
2.6 times the owner's text and 29% of them were longer than the 4,000-character excerpt
first stored inline, which cut a median 36% out of their middle. The replies file is never
searched (bin/vault_embed.py leaves it out of the index) and never loaded: a reader looks
one reply up by its time.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

VAULT = Path.home() / "obsidian_notes"
REPLIES = "replies"
RESEND_PREFIX = 12       # opening characters a resent message shares with the one it replaces
MIN_REPLY = 40      # shorter assistant texts are replies to pings ("ok"), not what the owner answers
# Not the owner's typing: harness-injected blocks, and prompts a schedule fires, which
# by this stack's convention open with a [tag].
_NOT_OWNER = re.compile(r"^\s*(<|\[[^\]\n]{1,80}\])")


def project_for(cwd: str, vault: Path = VAULT) -> str | None:
    """Same mapping as hooks/session-start.sh: the directory name, then a keyword."""
    projects = vault / "projects"
    if not projects.is_dir():
        return None
    name = re.sub(r"-+", "-", Path(cwd).name.replace(" ", "-").replace("_", "-").lower())
    if (projects / name).is_dir():
        return name
    low = cwd.lower()
    for d in sorted(p for p in projects.iterdir() if p.is_dir()):
        if any(len(k) >= 4 and k in low for k in d.name.split("-")):
            return d.name
    return None


def project_for_session(transcript: str, cwd: str, vault: Path = VAULT) -> str | None:
    """The project of the directory the session was STARTED in.

    The working directory at the time of a prompt is wherever the agent last `cd`-ed —
    in the session this was written in, two of the owner's messages would have been
    filed under other projects. Claude Code names a session's transcript folder after
    its launch directory (`/` `_` `.` turned into `-`), so that name is used first.
    """
    slug = Path(transcript).parent.name.lower() if transcript else ""
    projects = vault / "projects"
    if slug and projects.is_dir():
        names = sorted((p.name for p in projects.iterdir() if p.is_dir()), key=len, reverse=True)
        for n in names:
            if slug.endswith("-" + n):
                return n
        for n in sorted(names):
            if any(len(k) >= 4 and k in slug for k in n.split("-")):
                return n
    return project_for(cwd, vault)


def last_assistant_text(transcript: str) -> str:
    """The final text of the assistant's previous turn, from the tail of the transcript."""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 600_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") != "assistant" or d.get("isSidechain"):
            continue
        text = "\n".join(b.get("text", "") for b in d.get("message", {}).get("content", [])
                         if isinstance(b, dict) and b.get("type") == "text").strip()
        if len(text) >= MIN_REPLY:
            return text
    return ""


def _quote(reply: str) -> str:
    """Quoted line by line, so a heading inside a reply is never read as an entry."""
    return "\n".join("> " + ln for ln in reply.splitlines())


def _reply_under(path: Path, head: str) -> str:
    """The quoted reply stored under `head` when it is the final entry of `path`, else ''."""
    if not path.exists():
        return ""
    old = path.read_text(encoding="utf-8")
    last = old.rfind("\n## ")
    entry = old[last:].lstrip("\n") if last >= 0 else ""
    return entry.partition("\n")[2].strip() if entry.startswith(head) else ""


def _drop_last(path: Path, head: str) -> None:
    """Remove the final entry of `path` if it is the one under `head`."""
    if not path.exists():
        return
    old = path.read_text(encoding="utf-8")
    last = old.rfind("\n## ")
    if last >= 0 and old[last:].lstrip("\n").startswith(head):
        path.write_text(old[:last].rstrip("\n") + "\n", encoding="utf-8")


def _header(when: datetime, project: str | None, title: str, note: str) -> str:
    return (f"---\ndate: {when:%Y-%m}-01\ntags: [agent_util, said-log]\ntype: log\nstatus: active\n"
            + (f"project: {project}\n" if project else "")
            + f"---\n\n# {title}, {when:%Y-%m}" + (f" ({project})" if project else "") + f"\n\n{note}\n")


def append(vault: Path, project: str | None, when: datetime, session: str, prompt: str, reply: str) -> Path | None:
    """Append one entry; a no-op if this time and session are already in the month's file."""
    folder = (vault / "projects" / project / "said") if project else (vault / "agent" / "said")
    path = folder / f"{when:%Y-%m}.md"
    rpath = folder / REPLIES / f"{when:%Y-%m}.md"
    head = f"## {when:%Y-%m-%d %H:%M:%S} · session {session[:8]}"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if head in old:
        return None
    # A message interrupted, edited and sent again: the later version replaces the earlier.
    # Measured over 688 owner messages (2026-12-09): 47 followed another one with no reply
    # in between, and 46 of those were such resends, sharing 16 to 1,618 opening characters
    # (the edit is often early: "yes, i like the first one" became "yes, i like the
    # recommended one"); the one real follow-up shared none. So: same session, same answered
    # reply, and at least RESEND_PREFIX opening characters in common. The earlier rule
    # (120 characters of the first line) missed the edits made before that point.
    last = old.rfind("\n## ")
    if last >= 0 and f"· session {session[:8]}\n" in old[last:]:
        prev_head, _, prev_text = old[last:].lstrip("\n").partition("\n")
        a, b = prev_text.strip(), prompt.strip()
        k = 0
        while k < min(len(a), len(b)) and a[k] == b[k]:
            k += 1
        if k >= min(RESEND_PREFIX, len(a), len(b)) and k > 0 and _reply_under(rpath, prev_head) == _quote(reply):
            _drop_last(rpath, prev_head)
            old = old[:last].rstrip("\n") + "\n"
    if not old:
        folder.mkdir(parents=True, exist_ok=True)
        old = _header(when, project, "What the owner typed",
                      "Written by `bin/said.py` from a hook. Verbatim, and only the owner's words. Never "
                      "loaded whole: search it (vault_semantic_search with `folder`), or cite an entry by "
                      f"its time. The message each entry answers is in `{REPLIES}/{when:%Y-%m}.md` under the same time.")
    with path.open("w", encoding="utf-8") as f:
        f.write(old + f"\n{head}\n\n{prompt.strip()}\n")
    if reply:
        rold = rpath.read_text(encoding="utf-8") if rpath.exists() else ""
        if not rold:
            rpath.parent.mkdir(parents=True, exist_ok=True)
            rold = _header(when, project, "What the owner's messages answered",
                           "Written by `bin/said.py` from a hook: the assistant message that preceded each "
                           f"entry of `../{when:%Y-%m}.md`, in full, under the same time. Not searched, never "
                           "loaded whole: look one up by its time.")
        with rpath.open("w", encoding="utf-8") as f:
            f.write(rold + f"\n{head}\n\n{_quote(reply)}\n")
    return path


def cmd_capture(_args) -> int:
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    prompt = d.get("prompt") or ""
    if not prompt.strip() or _NOT_OWNER.match(prompt) or prompt.lstrip().startswith("/"):
        return 0
    transcript = d.get("transcript_path") or ""
    append(VAULT, project_for_session(transcript, d.get("cwd") or "."), datetime.now(),
           d.get("session_id") or "unknown", prompt, last_assistant_text(transcript))
    return 0            # prints nothing: a hook that speaks would cost context on every prompt


def cmd_backfill(args) -> int:
    root = Path.home() / ".claude" / "projects"
    n = 0
    for tf in sorted(root.glob("*/*.jsonl")):
        reply, session = "", tf.stem
        with tf.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("isSidechain"):
                    continue
                if d.get("type") == "assistant":
                    text = "\n".join(b.get("text", "") for b in d.get("message", {}).get("content", [])
                                     if isinstance(b, dict) and b.get("type") == "text").strip()
                    reply = text if len(text) >= MIN_REPLY else reply
                elif d.get("type") == "user" and not d.get("isMeta"):
                    c = d.get("message", {}).get("content")
                    if not isinstance(c, str) or not c.strip() or _NOT_OWNER.match(c) or c.lstrip().startswith("/"):
                        continue
                    if c.startswith("This session is being continued from a previous conversation"):
                        continue
                    project = project_for_session(str(tf), d.get("cwd") or ".")
                    if args.project and project != args.project:
                        continue
                    try:
                        when = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                    except (KeyError, ValueError):
                        continue
                    if append(VAULT, project, when, session, c, reply):
                        n += 1
    print(f"said: {n} entries added")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("capture").set_defaults(fn=cmd_capture)
    b = sub.add_parser("backfill")
    b.add_argument("--project")
    b.set_defaults(fn=cmd_backfill)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except Exception:           # a hook must never block a prompt
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
