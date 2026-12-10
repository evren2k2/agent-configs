#!/bin/bash

# Only snapshot on manual compacts — skip the agent loop's automatic ones.

# --- Capture hook JSON input ---
# Claude Code sends a JSON payload to stdin. We read it to check why this hook fired.
INPUT=$(cat)

# Check if the trigger was automated by the agent loop. Node serializes the
# payload without a space ("trigger":"auto"), so the old space-sensitive grep
# never matched and the heavy snapshot ran on every auto-compaction. Parse JSON.
TRIGGER=$(echo "$INPUT" | python3 -c "import sys,json; print(json.load(sys.stdin).get('trigger',''))" 2>/dev/null)
if [ "$TRIGGER" = "auto" ]; then
    echo '{"status": "skipped_auto"}'
    exit 0
fi

# Claude Code PreCompact hook: save snapshot to file, minimal output
# Keeps last 5 snapshots in file, outputs only checkpoint headers for recovery
# Hardened: all heavy ops wrapped in timeout, skip on failure, never hang.
VAULT="$HOME/obsidian_notes"
SNAPSHOT="$VAULT/agent/pre-compact-snapshot.md"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M')
SEPARATOR="---SNAPSHOT---"
GIT_TIMEOUT=3
FIND_TIMEOUT=3

# --- Build new snapshot entry (saved to file for future sessions) ---
ENTRY=$(cat <<ENTRY_EOF
$SEPARATOR
## Pre-Compact Snapshot — $TIMESTAMP

**CWD:** $PWD

### Git State
$(
    # Repos to snapshot: the vault + the current working repo only. Scanning every
    # repo under $HOME (the old behavior) blew the 10s hook timeout on NFS homes.
    REPOS="$VAULT"
    if [ -d "$PWD/.git" ] && [ "$PWD" != "$VAULT" ]; then
        REPOS="$REPOS $PWD"
    fi

    for REPO in $REPOS; do
        if [ -d "$REPO/.git" ]; then
            REPO_NAME=$(basename "$REPO")
            BRANCH=$(timeout "$GIT_TIMEOUT" git -C "$REPO" branch --show-current 2>/dev/null) || continue
            CHANGES=$(timeout "$GIT_TIMEOUT" git -C "$REPO" diff --stat 2>/dev/null | tail -1)
            STAGED=$(timeout "$GIT_TIMEOUT" git -C "$REPO" diff --cached --stat 2>/dev/null | tail -1)
            RECENT_COMMITS=$(timeout "$GIT_TIMEOUT" git -C "$REPO" log --oneline -3 2>/dev/null)
            echo "**$REPO_NAME ($BRANCH):**"
            [ -n "$CHANGES" ] && echo "- Unstaged: $CHANGES"
            [ -n "$STAGED" ] && echo "- Staged: $STAGED"
            [ -z "$CHANGES" ] && [ -z "$STAGED" ] && echo "- Clean working tree"
            echo "- Recent commits:"
            echo "$RECENT_COMMITS" | sed 's/^/  - /'
            echo ""
        fi
    done
)

### Vault Notes Modified Today
$(timeout "$FIND_TIMEOUT" find "$VAULT" -name "*.md" -not -path "*/.git/*" -not -path "*/.obsidian/*" -newermt "$(date +%Y-%m-%d)" 2>/dev/null | head -10 || echo "(find timed out)")

ENTRY_EOF
)

# --- Keep last 5 snapshots in file ---
if [ -f "$SNAPSHOT" ]; then
    EXISTING=$(awk -v sep="$SEPARATOR" '
        BEGIN { idx=0; entry="" }
        $0 == sep {
            if (entry != "") { entries[idx++] = entry }
            entry = ""
            next
        }
        { entry = entry "\n" $0 }
        END {
            if (entry != "") { entries[idx++] = entry }
            start = (idx > 4) ? idx - 4 : 0
            for (i = start; i < idx; i++) {
                print sep
                print entries[i]
            }
        }
    ' "$SNAPSHOT")
    echo "$EXISTING" > "$SNAPSHOT"
    echo "$ENTRY" >> "$SNAPSHOT"
else
    echo "$ENTRY" > "$SNAPSHOT"
fi

# --- Minimal output: routed to STDERR (>&2) so it doesn't pollute the hook's stdout JSON ---
echo "Compacted. Snapshot saved to vault." >&2
echo "" >&2

# List checkpoint headers. bin/checkpoint.py owns the ---CHECKPOINT--- format;
# this used to re-implement the scan with grep + sed.
CP_LIST=$(python3 "$HOME/.agent-configs/bin/checkpoint.py" list 2>/dev/null)
# The list grows with every project: show at most 40 lines and say how many more.
CP_N=$(printf '%s\n' "$CP_LIST" | grep -c .)
if [ "$CP_N" -gt 40 ]; then
    CP_LIST="$(printf '%s\n' "$CP_LIST" | head -40)"$'\n'"… $((CP_N - 40)) more: python3 ~/.agent-configs/bin/checkpoint.py list"
fi

if [ -n "$CP_LIST" ]; then
    echo "$CP_LIST" >&2
    echo "" >&2
    echo "Recovery: call vault_checkpoint(project=\"<name>\"): the matching checkpoint verbatim, or, in a" >&2
    echo "project with a node tree, the rebuild of the topic it was written in. Do not Read working-context.md whole, and do not" >&2
    echo "delegate the read to a subagent (a summary paraphrases away the paths and errors)." >&2
else
    echo "No checkpoints found. Recover from git log + file reads." >&2
fi

# --- Final JSON output for the hook parser ---
echo '{"status": "success"}'