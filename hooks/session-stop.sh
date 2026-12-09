#!/bin/bash
# Stop hook, agy only since 2026-12-09: nudge to persist session knowledge — but only
# on turns that actually produced vault work.
#
# Claude Code no longer binds this script. There a Stop hook's additionalContext makes
# the model take another turn (each fire cost at least one extra full-context request),
# so the same reminder is delivered on tool results instead: by validate-vault-write.sh
# on a vault note write, and by `checkpoint.py write`. agy's PostToolUse cannot speak to
# the model, so under agy Stop remains the only channel.
#
# Stop fires at the end of EVERY turn and there is no "last turn" signal, so rather than
# firing blindly (or only once per session) we gate on an activity marker that
# validate-vault-write.sh drops whenever a real vault note is written/edited. On each
# Stop we emit the reminder iff such work happened since the last reminder, then consume
# the marker — so the nudge lands on stops that FOLLOW meaningful work (including the
# session's last one), never on trivial turns, and re-arms for each new batch of work
# instead of being capped at once per session.
#
# Contract: stdin is the Claude-style payload hooks/agy-adapter.py builds; stdout is
# additionalContext JSON, which the adapter turns into agy's {"decision": "continue"}.

INPUT=$(cat)

# Session key — MUST match the derivation in validate-vault-write.sh so we find
# the marker it wrote. Falls back to a per-day key when no session id is present
# (e.g. some agy invocations); both scripts fall back identically, so they pair.
KEY=$(echo "$INPUT" | python3 -c "import sys,json,hashlib
d=json.load(sys.stdin)
k=d.get('session_id') or d.get('transcript_path') or ''
print(hashlib.sha256(k.encode()).hexdigest()[:16] if k else '')" 2>/dev/null)
[ -z "$KEY" ] && KEY="day-$(date +%Y-%m-%d)"

MARK_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/agent-configs/stop-reminders"
ACTIVITY="$MARK_DIR/activity-$KEY"

[ -e "$ACTIVITY" ] || exit 0     # no vault work since the last reminder → stay quiet
rm -f "$ACTIVITY"                # consume it; the next vault write re-arms the reminder

# The text is hooks/reflect-reminder.txt, shared with the two places Claude Code hears
# it. It asks three things, deliberately separated by CLASS: the old single "did any
# reusable pattern emerge?" was asked at end-of-turn with session specifics at peak
# salience, so it returned a situation-specific technical lesson every time — 30 of 30
# entries, none of which ever recurred, in a file nothing read. Knowledge and disposition
# need different questions because they come from different places: knowledge from what
# the work taught, disposition from where the USER had to correct us. The how-to for the
# queue (propose / seen --match / --scope / --origin) lives in the instructions'
# "Knowledge vs Dispositions" section; the reminder only points at it.
MSG=$(cat "$(dirname "$0")/reflect-reminder.txt" 2>/dev/null)
[ -n "$MSG" ] || exit 0
python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"Stop","additionalContext":sys.argv[1]}}))' "$MSG"
