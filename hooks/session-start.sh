#!/bin/bash
# Claude Code SessionStart hook: minimal bootstrap
# Agent loads deeper context via subagent when needed
#
# usage: session-start.sh [global|project]      (no argument: both parts)
#
# OUTPUT SIZE. Claude Code keeps a hook's output in context only up to 10,000
# characters; past that the model gets a 2 KB preview and a file path. Measured
# 2026-12-09 in a throwaway session: 9,900 characters stayed inline, 10,100 were
# persisted, every hook command is judged on its own, and JSON additionalContext is
# capped the same way. In rtlgen this output had grown to 12 KB, so 19 of 19 sessions
# got the preview and 3 never opened the file: they ran without the working mode.
# Hence two things. settings.json binds this script twice, `global` and `project`, so
# each part has its own cap. And each part keeps itself under BUDGET, saying plainly
# what did not fit and which file to read, instead of being cut silently. With no
# argument both parts print (agy through hooks/agy-adapter.py, which has no cap, and
# manual runs).
PART="${1:-all}"
BUDGET=9400      # bytes per part; bytes >= characters, so this errs on the safe side
VAULT="$HOME/obsidian_notes"
CWD="$PWD"

bytes() { local LC_ALL=C; echo "${#1}"; }

# Print header "$1" and the lines of "$2" while they fit in "$3" bytes. If some do not
# fit, say how many and name the file to read ("$4"): never a silent cut.
fit_lines() {
    local LC_ALL=C header="$1" lines="$2" room="$3" path="$4" out n=0 total line
    total=$(printf '%s\n' "$lines" | grep -c .)
    out="$header"
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        [ $(( ${#out} + ${#line} + 300 )) -gt "$room" ] && break
        out+=$'\n'"$line"; n=$((n + 1))
    done <<< "$lines"
    if [ "$n" -lt "$total" ]; then
        out+=$'\n'"  $((total - n)) more line(s) did not fit in this hook's output. READ $path IN FULL NOW, before any other action."
    fi
    printf '%s\n' "$out"
}

# Last line of defence for a part: whatever it printed, never hand Claude Code more than
# BUDGET bytes. Cut at a line end and say so.
clamp() {
    local LC_ALL=C text
    text=$(cat)
    if [ "${#text}" -le "$BUDGET" ]; then
        [ -n "$text" ] && printf '%s\n' "$text"
        return
    fi
    text="${text:0:$((BUDGET - 200))}"
    printf '%s\n… output cut at %s bytes: run `bash ~/.agent-configs/hooks/session-start.sh %s` to see all of it.\n' "${text%$'\n'*}" "$BUDGET" "$1"
}

# --- Detect matching project by CWD name mapping ---
REPO_NAME=$(basename "$CWD")
MAPPED_NAME=$(echo "$REPO_NAME" | sed -e 's/ /-/g' -e 's/_/-/g' | tr '[:upper:]' '[:lower:]' | sed -e 's/--/-/g')
MATCHED_PROJECT=""

if [ -d "$VAULT/projects/$MAPPED_NAME" ]; then
    MATCHED_PROJECT="$MAPPED_NAME"
else
    # Fallback to keyword matching if explicit mapping fails
    for PROJECT_DIR in "$VAULT/projects"/*/; do
        [ -d "$PROJECT_DIR" ] || continue
        PROJECT_NAME=$(basename "$PROJECT_DIR")
        IFS='-' read -ra KEYWORDS <<< "$PROJECT_NAME"
        for KEYWORD in "${KEYWORDS[@]}"; do
            [ ${#KEYWORD} -lt 4 ] && continue
            if echo "$CWD" | grep -qi "$KEYWORD"; then
                MATCHED_PROJECT="$PROJECT_NAME"
                break 2
            fi
        done
    done
fi

# Checkpoint headers are deliberately NOT listed here. The scan that used to build
# CHECKPOINT_LINES was dead code — computed on every session start, never emitted.
# To surface them, print `checkpoint.py list` output; to read one, the agent calls
# vault_checkpoint(project=...) on demand, which costs nothing until it is needed.

# ---------------------------------------------------------------- global part
# What holds in every project: the vault, the user's global dispositions, and the
# generic once-per-session lines.
emit_global() {
    local head disp_hdr="" disp="" tail="" pending
    head="Vault: ~/obsidian_notes/
Vault MCP tools (pre-approved, callable as mcp__vault-mcp__<name>): vault_project | vault_semantic_search | vault_find | vault_show | vault_links | vault_checkpoint
  A short name that does not resolve means the schema is unfetched, not that the tool is missing — fetch it, do not fall back to Read/Grep."
    # Global learned dispositions: the user's rulings on how to work in EVERY project.
    # They live in the vault, not the repo, and are printed here rather than installed as a
    # rules file — there is no link step to forget.
    LD="$VAULT/agent/learned-dispositions.md"
    if [ -f "$LD" ] && grep -q '^- ' "$LD"; then
        disp_hdr="LEARNED DISPOSITIONS — binding in every project (agent/learned-dispositions.md):"
        disp=$(grep '^- ' "$LD")
    fi
    # --- Dispositions awaiting the user's decision (silent when there are none) ---
    # READY used to be visible only in the `propose` output of the turn it happened; if the
    # agent did not ask then, nothing reminded anyone. Surface it at the start of every session.
    pending=$(timeout 5 python3 "$HOME/.agent-configs/bin/instincts.py" pending 2>/dev/null)
    [ -n "$pending" ] && tail+="$pending"$'\n'
    # --- Cache keep-alive (Claude Code only: it needs CronCreate and Anthropic's prompt cache) ---
    if [ -n "$CLAUDECODE" ]; then
        tail+="Cache keep-alive: once per session — at the start of long or large-context work, or when launching a long-running shell/subagent — ask the user whether to keep the cache warm while they are away; if yes, use the cache-keepalive skill."$'\n'
    fi
    # --- Santa Method (surfaced only when a reviewer backend is configured) ---
    # Gitignored, machine-local config (copied from the tracked santa-method.json.example).
    SANTA_CONFIG="$HOME/.agent-configs/santa-method.json"
    if [ -f "$SANTA_CONFIG" ] && grep -q '"command"' "$SANTA_CONFIG" 2>/dev/null; then
        tail+="Santa Method: reviewer backend configured. For high-stakes output (RTL, verification infra, production scripts), invoke the santa-method skill and pass both reviewers before shipping."$'\n'
    fi

    echo "$head"
    if [ -n "$disp" ]; then
        if [ $(( $(bytes "$head") + $(bytes "$disp_hdr$disp") + $(bytes "$tail") )) -le "$BUDGET" ]; then
            echo "$disp_hdr"
            echo "$disp"
        else
            fit_lines "$disp_hdr" "$disp" $(( BUDGET - $(bytes "$head") - $(bytes "$tail") )) "~/obsidian_notes/agent/learned-dispositions.md"
        fi
    fi
    printf '%s' "$tail"
}

# --------------------------------------------------------------- project part
# What holds for the project of the CWD: where its notes and last checkpoint are, its
# working mode, and the opening of the user's intent note.
emit_project() {
    if [ -z "$MATCHED_PROJECT" ]; then
        echo "Action: Use vault_find or vault_project to locate project context."
        return
    fi
    local head="" wm_hdr="" wm="" intent="" intent_hdr intent_rule reads="" f
    # A project with a node tree is rebuilt by topic (bin/tree.py): one call returns the
    # nodes last worked in, so the lines below say that instead of "the last checkpoint".
    TREE=$(ls "$VAULT/projects/$MATCHED_PROJECT/tree/"*.md 2>/dev/null | head -1)
    [ -f "$VAULT/projects/$MATCHED_PROJECT/intent.md" ] && TREE=""      # checkpoint.py tree_mode(): not with an intent note

    # After a compaction the summary is all the model has, and standing instructions
    # are what a summary loses: on 2026-11-13 an rtlgen session worked seven and a half
    # hours from checkpoints alone and broke three procedure lines. Name the reads
    # first, in a few lines, where they cannot be the part that is cut.
    if [ -n "$COMPACTED" ]; then
        for f in intent.md decisions/procedure.md decisions/constraints.md; do
            [ -f "$VAULT/projects/$MATCHED_PROJECT/$f" ] && reads+="${reads:+, }projects/$MATCHED_PROJECT/$f"
        done
        # The owner's rule (2026-12-09): the rebuild waits for them. Rebuilding while
        # nobody is there grows the context again and invites the next idle compaction:
        # compact, rebuild, idle, compact.
        head+="CONTEXT WAS JUST COMPACTED — the summary above is lossy, and standing instructions are what it loses."$'\n'
        head+="  - If the user is not here (a schedule, a ping or a task notification started this turn): do not rebuild and start nothing new. Reply briefly and wait for them."$'\n'
        head+="  - When the user's next message arrives, rebuild before anything else:"
        if [ -f "$VAULT/projects/$MATCHED_PROJECT/working-context.md" ]; then
            if [ -n "$TREE" ]; then
                head+=" mcp__vault-mcp__vault_checkpoint(project=\"$MATCHED_PROJECT\"), which returns the whole rebuild for the topic you were in (tree nodes, the owner's words they cite, what was in flight);"
            else
                head+=" mcp__vault-mcp__vault_checkpoint(project=\"$MATCHED_PROJECT\") and its Rebuild List;"
            fi
        fi
        [ -n "$reads" ] && head+=" read in full: $reads;"
        head+=" then say that you did."$'\n'
    fi

    head+="CWD project: $MATCHED_PROJECT"$'\n'
    head+="Action: Call vault_project(name=\"$MATCHED_PROJECT\") to map this project's notes."$'\n'
    if [ -f "$VAULT/projects/$MATCHED_PROJECT/working-context.md" ]; then
        if [ -n "$TREE" ]; then
            head+="Last session: mcp__vault-mcp__vault_checkpoint(project=\"$MATCHED_PROJECT\") rebuilds the topic last worked in, in one call: the tree nodes from the root"$'\n'
            head+="              down, the owner's words they cite, what was in flight. node=\"<id>\" rebuilds another topic instead."$'\n'
            head+="              (fallback: python3 ~/.agent-configs/bin/checkpoint.py read --project $MATCHED_PROJECT [--node <id>])."$'\n'
            head+="              Write checkpoints ONLY with \`checkpoint.py write --project $MATCHED_PROJECT --node <id>\` — never append to working-context.md by hand."$'\n'
        else
            head+="Last session: mcp__vault-mcp__vault_checkpoint(project=\"$MATCHED_PROJECT\") reads the last checkpoint verbatim"$'\n'
            head+="              (fallback: python3 ~/.agent-configs/bin/checkpoint.py read --project $MATCHED_PROJECT)."$'\n'
            head+="              Write checkpoints ONLY with \`checkpoint.py write --project $MATCHED_PROJECT\` — never append to working-context.md by hand."$'\n'
        fi
    fi
    # Project working mode: the user's standing rulings on how THIS project is run
    # (agent role, tooling, process). Promoted project-scoped dispositions live here.
    # Printed verbatim because they must bind before the first action, and because on
    # 2026-09-21 the same rulings were lost when a checkpoint dropped its ledger.
    WM="$VAULT/projects/$MATCHED_PROJECT/decisions/working-mode.md"
    if [ -f "$WM" ]; then
        wm_hdr="WORKING MODE — binding for $MATCHED_PROJECT (projects/$MATCHED_PROJECT/decisions/working-mode.md; overrides generic hook lines):"
        # Every rule line, not the first 25: a `head -25` here hid 16 of rtlgen's 41 rules
        # from every session without a word. The budget below decides what fits and says so.
        wm=$(grep '^- ' "$WM")
    fi
    # The user's intent note: approved statements of what they want, in their voice.
    # Only `## What this is` is printed; Decided / Open are read when the task touches
    # them. Agents may append an approved statement and never edit an existing line
    # (hooks/guard-intent.sh refuses anything else).
    IN="$VAULT/projects/$MATCHED_PROJECT/intent.md"
    if [ -f "$IN" ]; then
        intent_hdr="INTENT — projects/$MATCHED_PROJECT/intent.md is the user's intent note (append-only for agents)"
        intent_rule="  Decided / Open: read the sections the task touches (vault_semantic_search finds them). New intent this session: only a present-tense standing want (not a yes/no on the plan, an operational ask or a how-to-work rule) is a delta item; draft it in the user's voice, get their approval, append it to its section citing the dN and copy the quote to archive/intent-provenance.md. Raise items with the user in words, never by statement id or workplan tag."
        intent="$intent_hdr:"$'\n'"$(awk '/^## What this is/{f=1;next} /^## /{f=0} f' "$IN" | sed '/^[[:space:]]*$/d' | head -12)"$'\n'"$intent_rule"
    fi

    # Over budget: the intent opening becomes a pointer first (it is a description),
    # then working mode keeps the lines that fit and names the file for the rest.
    if [ -n "$intent" ] && [ $(( $(bytes "$head") + $(bytes "$wm_hdr$wm") + $(bytes "$intent") )) -gt "$BUDGET" ]; then
        intent="$intent_hdr. Its \`## What this is\` did not fit in this hook's output: READ that section NOW, before any other action."$'\n'"$intent_rule"
    fi
    printf '%s' "$head"
    if [ -n "$wm_hdr" ]; then
        if [ $(( $(bytes "$head") + $(bytes "$wm_hdr$wm") + $(bytes "$intent") )) -le "$BUDGET" ]; then
            echo "$wm_hdr"
            [ -n "$wm" ] && echo "$wm"
        else
            fit_lines "$wm_hdr" "$wm" $(( BUDGET - $(bytes "$head") - $(bytes "$intent") )) "~/obsidian_notes/projects/$MATCHED_PROJECT/decisions/working-mode.md"
        fi
    fi
    [ -n "$intent" ] && echo "$intent"
}

case "$PART" in
    global)
        emit_global | clamp global
        ;;
    *)
        # The hook input (JSON on stdin) says why the session is starting; only `compact`
        # changes what is printed. Never wait on a terminal or on a pipe nobody closes.
        INPUT=""
        [ -t 0 ] || IFS= read -r -t 0.5 -d '' INPUT
        COMPACTED=""
        [[ "$INPUT" =~ \"source\"[[:space:]]*:[[:space:]]*\"compact\" ]] && COMPACTED=1
        if [ "$PART" = "project" ]; then
            emit_project | clamp project
        else
            emit_global
            emit_project
        fi
        ;;
esac
exit 0
