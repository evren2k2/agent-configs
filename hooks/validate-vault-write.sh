#!/bin/bash
# PostToolUse hook: validate writes to obsidian vault
# Reads JSON from stdin, checks file conventions

INPUT=$(cat)

# Extract file_path from tool input JSON
FILE_PATH=$(echo "$INPUT" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    ti = d.get('tool_input', d)
    print(ti.get('file_path', ''))
except: pass
" 2>/dev/null)

# Only validate writes to obsidian_notes
case "$FILE_PATH" in
    */obsidian_notes/*) ;;
    *) exit 0 ;;
esac

# Skip non-md files
case "$FILE_PATH" in
    *.md) ;;
    *.yaml|*.yml|*.sh|*.log) exit 0 ;;
    *) exit 0 ;;
esac

BASENAME=$(basename "$FILE_PATH")

# Skip system files that are exempt from conventions
case "$BASENAME" in
    session-log.md|open-questions.md|connections.md|README.md) exit 0 ;;
esac

# Skip scripts directory
case "$FILE_PATH" in
    */scripts/*) exit 0 ;;
esac

# Meaningful vault work happened (any real vault note past the exempt/system/script
# filters above, whether or not the validation below passes — a write is work either
# way), so the reflection reminder (hooks/reflect-reminder.txt) is due.
#
# Claude Code: deliver it HERE, on a tool result the model is about to read anyway, at
# most once an hour per session. It used to be delivered at Stop, where additionalContext
# makes the model take another turn: measured 2026-11-06 → 12-09, 87 fires each cost at
# least one extra full-context request and 39 of them answered "nothing to queue".
# `checkpoint.py write` prints the same text, which covers sessions that write to the
# vault through the shell and never trip this hook.
#
# agy: PostToolUse cannot speak to the model there, so the marker is still left for
# session-stop.sh (bound in .antigravity/plugins/obsidian/hooks.json), keyed identically.
AKEY=$(echo "$INPUT" | python3 -c "import sys,json,hashlib
d=json.load(sys.stdin)
k=d.get('session_id') or d.get('transcript_path') or ''
print(hashlib.sha256(k.encode()).hexdigest()[:16] if k else '')" 2>/dev/null)
[ -z "$AKEY" ] && AKEY="day-$(date +%Y-%m-%d)"
ADIR="${XDG_CACHE_HOME:-$HOME/.cache}/agent-configs/stop-reminders"
mkdir -p "$ADIR" 2>/dev/null
find "$ADIR" -type f -mtime +7 -delete 2>/dev/null       # keep the marker dir bounded
REMINDER=""
if [ -n "$CLAUDECODE" ]; then
    if [ -z "$(find "$ADIR/reminded-$AKEY" -mmin -60 2>/dev/null)" ]; then
        : > "$ADIR/reminded-$AKEY"
        REMINDER=$(cat "$(dirname "$0")/reflect-reminder.txt" 2>/dev/null)
    fi
else
    : > "$ADIR/activity-$AKEY"
fi

ERRORS=""

# Check 1: Frontmatter exists
if [ -f "$FILE_PATH" ]; then
    FIRST_LINE=$(head -1 "$FILE_PATH")
    FIRST_LINE="${FIRST_LINE#$'\xEF\xBB\xBF'}"   # strip a leading UTF-8 BOM (read elsewhere via utf-8-sig)
    if [ "$FIRST_LINE" != "---" ]; then
        ERRORS+="MISSING FRONTMATTER: File does not start with YAML frontmatter (---). Every vault note MUST have frontmatter with date, tags, type, status.\n"
    fi
fi

# Check 2: Filename is lowercase-hyphenated (allow digits, dots for dates)
if echo "$BASENAME" | grep -qE '[A-Z ]'; then
    ERRORS+="BAD FILENAME: '$BASENAME' contains uppercase or spaces. Must be lowercase-hyphenated (e.g., my-note.md).\n"
fi

# Check 3: No collision-prone generic names
case "$BASENAME" in
    _index.md|index.md|Home.md|home.md)
        ERRORS+="COLLISION-PRONE FILENAME: '$BASENAME' will collide if multiple projects use the same name. Use a descriptive project-prefixed name instead.\n"
        ;;
esac

# Check 4: Has at least one wikilink
if [ -f "$FILE_PATH" ]; then
    if ! grep -q '\[\[' "$FILE_PATH"; then
        ERRORS+="NO WIKILINKS: File has no [[wikilinks]]. Every vault note must link to at least one related note.\n"
    fi
fi

# Check 5: size budgets, enforced where a note is WRITTEN. A file an agent reads must not
# grow with the age of the project: a node that outgrows its budget splits into children,
# a note that outgrows its limit splits by topic. Bounding what a tool returns does not
# help while the longer file is still there to be read.
if [ -f "$FILE_PATH" ]; then
    case "$FILE_PATH" in
        */tree/*)
            NODE_CHARS=$(wc -m < "$FILE_PATH" 2>/dev/null || echo 0)
            if [ "$NODE_CHARS" -gt 6000 ]; then
                ERRORS+="OVER BUDGET: this node is $NODE_CHARS characters; a node's budget is 6,000. Split it: move a group of its open items into a child node (same folder, \`parent:\` set to this node) and leave one line pointing at the child. Do not make room by deleting what is still open.\n"
            fi
            ;;
        *)
            NOTE_LINES=$(wc -l < "$FILE_PATH" 2>/dev/null || echo 0)
            if [ "$NOTE_LINES" -gt 800 ]; then
                ERRORS+="OVER LIMIT: this note is $NOTE_LINES lines; the limit is 800. Split it by topic into notes that link to each other, or start a new dated note and link back, instead of appending here.\n"
            fi
            ;;
    esac
fi

MSG=""
if [ -n "$ERRORS" ]; then
    MSG=$(printf 'VAULT WRITE VALIDATION FAILED for %s:\n%b\nFix these issues in the file you just wrote.' "$BASENAME" "$ERRORS")
fi
if [ -n "$REMINDER" ]; then
    MSG="${MSG:+$MSG

}$REMINDER"
fi
if [ -n "$MSG" ]; then
    # PostToolUse plain stdout is invisible to the model; emit additionalContext
    # JSON (exit 0, non-blocking) so Claude actually sees it.
    python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":sys.argv[1]}}))' "$MSG"
fi
