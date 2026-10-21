#!/bin/bash
# PreToolUse hook (Write | Edit | Bash): projects/<p>/intent.md is the USER's intent note.
# An agent may only APPEND to it — a statement the user approved, with its provenance.
# Any write that changes or removes an existing line is refused (exit 2 → the model sees
# the reason and must ask the user to make the edit themselves). Creating the file is
# allowed: that is the migration step, done after the user approved the draft.
# Claude Code only: the agy adapter has no pre-tool event (see hooks/agy-adapter.py).
#
# Scope: a path token `.../projects/<p>/intent.md` (with or without obsidian_notes) or a
# bare `intent.md` (after a `cd` into the project). `/tmp/x/intent.md` is not guarded,
# `intent.md.bak` is not guarded. The Bash branch is a tripwire over the command text:
# a destructive command and the guarded path in the same simple command refuse; heredoc
# bodies are data and are ignored unless piped to an interpreter.
INPUT=$(cat)
python3 - "$INPUT" <<'PY'
import json, os, re, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
tool = d.get("tool_name", "")
ti = d.get("tool_input", {}) or {}
if not isinstance(ti, dict):
    sys.exit(0)
GUARDED_PATH = re.compile(r"obsidian_notes/projects/[^/\s'\"]+/intent\.md(?![\w.])")
PATH_TOKEN = r"(?:\S*projects/[^/\s]+/|(?<![\w./-]))intent\.md(?![\w.])"   # a path token to the note

def refuse(why):
    print("INTENT NOTE IS APPEND-ONLY FOR AGENTS: " + why +
          " Append an approved statement instead (Edit with old_string = the last line and "
          "new_string = that line plus the new entry, or `cat >> ... intent.md`), or ask the "
          "user to make the change by hand.", file=sys.stderr)
    sys.exit(2)

if tool == "Write":
    path = ti.get("file_path", "") or ""
    if not GUARDED_PATH.search(path):
        sys.exit(0)
    if not os.path.exists(path):
        sys.exit(0)                                   # creation after the user approved the draft
    cur = open(path, encoding="utf-8").read()
    new = ti.get("content", "") or ""
    if new.startswith(cur.rstrip("\n")):
        sys.exit(0)
    refuse("Write would change existing lines of " + path + ".")
elif tool == "Edit":
    path = ti.get("file_path", "") or ""
    if not GUARDED_PATH.search(path):
        sys.exit(0)
    old, new = ti.get("old_string", "") or "", ti.get("new_string", "") or ""
    if ti.get("replace_all"):
        refuse("replace_all on " + path + ".")
    tail = new[len(old):] if new.startswith(old) else None
    # A pure append: old_string is kept whole and the addition starts on a new line, so
    # no existing line is extended in place ("foo" -> "foobar" would change "foo baz").
    if tail is not None and (tail == "" or tail.startswith("\n") or old.endswith("\n")):
        sys.exit(0)
    refuse("Edit would change or remove existing text in " + path + ".")
elif tool == "Bash":
    cmd = ti.get("command", "") or ""
    if "intent.md" not in cmd:
        sys.exit(0)
    # Drop heredoc bodies unless the heredoc feeds an interpreter: prose is not a command.
    def strip_heredocs(text):
        out, i = [], 0
        pat = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\2[ \t]*(?=\n|$)", re.S)
        for m in pat.finditer(text):
            opener = text[text.rfind("\n", 0, m.start()) + 1:m.start()] + text[m.start():m.end()].split("\n", 1)[0]
            out.append(text[i:m.start()])
            keep = re.search(r"\|\s*(sudo\s+)?(bash|sh|zsh|python\d*|perl|ruby|node)\b", opener) is not None
            out.append(m.group(0) if keep else text[m.start():m.end()].split("\n", 1)[0])
            i = m.end()
        out.append(text[i:])
        return "".join(out)
    scan = strip_heredocs(cmd)
    P = PATH_TOKEN
    OPT = r"(?:-\S+\s+)*"
    destructive = [
        rf"\bsed\s+{OPT}-i\S*\s[^\n;&|]*{P}",
        rf"\bperl\s+{OPT}-[a-zA-Z]*i\S*\s[^\n;&|]*{P}",
        rf"(^|\s)>(?!>)\s*{P}",
        rf"\btee\s+(?!-a\b|--append\b){OPT}{P}",
        rf"\brm\s+{OPT}{P}",
        rf"\bmv\s+{OPT}\S+\s+{P}",            # onto the note
        rf"\bmv\s+{OPT}{P}\s",                 # away from the note
        rf"\b(?:cp|install)\s+{OPT}\S+\s+{P}",
        rf"\bdd\b[^\n;&|]*\bof={P}",
        rf"\btruncate\s+{OPT}{P}",
        rf":\s*>\s*{P}",
    ]
    for seg in re.split(r"&&|\|\||;|\n|(?<!\|)\|(?!\|)", scan):
        if "intent.md" not in seg:
            continue
        for rx in destructive:
            if re.search(rx, seg):
                refuse("the shell command rewrites, truncates, copies over, moves or deletes an intent note.")
sys.exit(0)
PY
