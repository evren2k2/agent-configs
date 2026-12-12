---
name: checkpoint
description: Use when context is getting heavy, at natural breakpoints between subtasks, or when the user asks to checkpoint — writes where the work stopped, what the next agent must read, and what the user asked for, to a recoverable file before compaction
---

# Checkpoint

Dump your working context to a project-specific file in the vault so it survives
compaction or a session boundary. Keeps the last 5.

A checkpoint is not a status report. It is **a briefing for the next agent**, and its
job is to answer four questions in this order:

1. **What did the user actually ask for** — everything, in their words, including the
   corrections they made along the way.
2. **What was being worked on, and how.**
3. **What did the user clarify, decide, or reject** — and what changed as a result.
4. **What must the next agent read to rebuild this context** without losing the intent.

Question 1 is the one that decays fastest and matters most. Progress can be
re-derived from the repo; intent cannot be re-derived from anything.

## Which section applies

Three kinds of project, told apart by what the project's vault folder holds:

- **`tree/`** (and no `intent.md`): *Projects with a node tree* below. The other sections on
  writing, the ledger and the Rebuild List do not apply.
- **`intent.md`**: delta mode, the next section, then *Writing*.
- **neither**: legacy ledger mode, described at the end of the next section, then *Writing*.

## When to Use

- User says `/checkpoint`
- You sense context is getting large (long session, many tool calls)
- You're about to pivot to a different task
- Before the user runs `/compact`

## Intent: the note is the record, the checkpoint carries the delta

A project whose folder holds `intent.md` is in **delta mode**. The intent note is the
user's: statements of what they want, in their voice, each approved by them. Agents append
approved statements and never edit a line (under Claude Code `hooks/guard-intent.sh` refuses
anything else; under agy this rule is the only guard; reordering or rewording is the user's,
by hand). The session hook prints its `## What this
is`; `## Decided` and `## Open` are read when the task touches them.

**The shape of the note** (settled with the user on the first migration, rtlgen 2026-10-21):

- `## What this is` is factual and third person, with no first person and no "where we are
  today": the proposition, what the abstraction or system gives, what the work shows, and
  pointers to the direction files. Where the work stands belongs to the checkpoint.
- `## Decided` is grouped into **topical sections**, each statement numbered by a section
  letter (`a1`, `b3`, `h12`). Order inside a section is logical, not chronological; moving
  and renumbering within a section is expected and fine, which is why the letter keeps a
  change local. Statements say what is wanted and why; caveats, work items and
  instructions to the agent go to working-mode, the tracker or the checkpoint instead.
- A statement **summarises and cites** its provenance: `(ledger 76, 1)`, `(dictation §2)`,
  `(d14)`. **No inline quotes in the note** — the quotes live in the project's quote record,
  `projects/<p>/archive/intent-provenance.md` (the migrated ledger, the user's dictations,
  and every delta item once it is absorbed). First person is welcome where the user is
  uncertain ("I expect", "I think"); it is theirs.
- **Never a workplan id** (`C8`, `D1`, `exp5`): name the thing. Statement ids are
  cross-references inside the file; when an item is raised with the user it is described
  in words, never cited by id (behavioral-guidelines §5).
- When drafting a statement about anyone who writes in the DSL, say "the DSL author", never "I": the owner is the repo author, not every author (rtlgen, 2026-10-31; moved here from the disposition queue 2026-11-06).
- `## Open` lists the questions the user still owes, each described and pointing at the
  statements it touches; `## Retired` names what superseded each retired direction.

In delta mode the checkpoint carries **`### Intent delta`** instead of a ledger: only
what the user said since the last checkpoint that is not yet in the note. One item per
thing they specified, clarified, corrected or rejected, **if it passes the durability
test**: it reads as a present-tense standing want ("I want the suite budgeted so one test
cannot hold it"), not as a record of what happened ("I approved the probe"). A yes/no on
the current plan, an operational ask (launch, wrap up, checkpoint, keep-alive) or a rule
about how to work is not intent: the first two go to Key Decisions or Progress, the third
to the `instincts.py` queue. The ledger grew to 427 items because it had no such test.

```
- [YYYY-MM-DD] <draft statement in the user's voice, present tense> — source: "<their words, ≤ 200 chars>"
```

`checkpoint.py write` assigns each new item a `dN` id, carries the pending ones forward,
and drops an item as soon as `intent.md` cites its `dN`. Before it lands in the note the
user approves or edits the wording; the agent then appends the statement to its section
citing `(dN)` **and** appends the delta line verbatim to the quote record, so the quote
survives the checkpoint buffer. If a delta item has been pending for more than a session,
ask. A longer stream of thought from the user is stored verbatim in the quote record as a
numbered section and cited as `(dictation §n)`.

A conflict between what the user asks now and a Decided item is a **question** ("earlier
you decided X; this changes it — confirm?"), never an objection or a ruling held against
them. The plan, its milestones and the note itself are theirs to revise at any time.

**Legacy ledger mode** (no `intent.md` yet): `### User Intent` is the numbered, verbatim,
carried-forward ledger, and every clarification, constraint, correction, rejected approach
and binding definition goes in it in the user's words. Once it is large,
`vault_checkpoint` cuts it to the newest items that fit the read budget and says so.
**Migration**: `checkpoint.py migrate --project <p>` writes the per-item draft to `inbox/`;
that draft is the **audit trail**, not what the user reads. The agent reads the whole
ledger, writes a **consolidated proposal** in the shape above (one file, ready to become
`intent.md`), the user edits it in place in Obsidian and dictates where words are missing,
and the agent fills the draft's per-item fields (`→ c4` or `transient — <reason>`) so every
ledger item is accounted for. When the user says it is done: strip the review block, write
`intent.md`, move the draft with the dictations to `archive/intent-provenance.md`, and
write the next-session brief (intent-versus-code check) into the project's tracker.

## Projects with a node tree: the checkpoint is a cursor

A project whose vault folder has `tree/` (and no `intent.md`) keeps its open work as a tree
of small node notes, one per topic (`bin/tree.py` has the design). Work there is not serial:
the user moves between topics and comes back. So the checkpoint does not carry the project;
it says **which nodes you were in and what was in flight**, and a topic set aside costs
nothing until someone returns to it.

**A node** is `projects/<p>/tree/<id>.md`:

```yaml
---
id: cache-expiry            # the file name without .md
title: Cache expiry: how long an entry may live
parent: cache-design        # the id of the node above; only the root has `parent: none`
status: active              # active | backlog | parked | completed (parked: set aside on the user's word)
needs: [rollout, auth-tokens]   # optional: nodes in OTHER branches whose settled part this topic rests on
date: YYYY-MM-DD
tags: [<project>, node-tree]
type: concept
project: <project>
---
```

with the sections `## Question`, `## Why it matters`, `## Settled so far`, `## Open`,
`## Read to resume`, `## Ruled out`, `## State`. A parent names each child in a line. A node
whose `parent:` does not name another node is read as a second root and rebuilt without the
real root's lines; the write reports it.

**`needs:` is how a topic gets what another branch settled.** A rebuild is the path from the
root, so a result settled in a sibling or in another branch is not in it. Name that node in
`needs:` and every rebuild of this topic prints its `## Settled so far` section, once (not
its open items or state: `node="<id>"` rebuilds that topic). A need named by a branch node
holds for every node under it, so put it at the highest node whose whole subtree rests on
it. Needs are one step: what a needed node itself needs is not followed. So name the node
that HOLDS the result (a branch whose results live in its children has nothing settled to
print, and the rebuild says so), and write a settled line so that it stands on its own, not
as "as above, but". Use it for a real dependency, not for "related"; a need that names no
node is reported by the read and the write.

**Before you write the checkpoint**, put things where the next rebuild of the topic finds them:

1. **State goes in the node.** Overwrite the `## State` section of each node you worked in
   (what is done, what is next). Move anything settled into `## Settled so far`, anything
   dropped into `## Ruled out`. A node over its budget (6,000 characters) splits: move a
   group of open items into a child node and leave one line pointing at it.
2. **A standing statement of the user's goes in the node it belongs to**, as one line that
   quotes their operative words and cites where they are from:
   `Entries are per user: "per user, always, even on the shared plan" (said 2026-03-04 14:21:07).`
   The time is the entry's heading in the message log, `projects/<p>/said/`; older projects
   also have a numbered record in the checkpoint, cited as `ledger 23`. In a line that cites
   the user, double quotation marks are for words the cited source contains: the rebuild and
   the checkpoint write check each quote and report one that is not there. A message you
   quote from is not reprinted in a rebuild, because the node holds the words; one you cite
   without quoting is printed whole, so quote. Where the words you quote contain the user's
   own quotation marks, put the whole quote in curly ones (“the "cells" wording is fine”).
   Mark the line *unconfirmed* until the user has read it (below); this is the one kind of
   decision written down without asking first.
   Under agy no message log is written: quote the words and give the date, with no citation.
3. **Something that fits no node** gets a new node under the right parent, or a line in the
   root if it holds for every topic.
   The root has the budget of any node and is printed in every rebuild. When it fills it
   splits like any node: move a group of the project-wide statements into a child (under
   `## Settled so far` there, which is what a need prints), keep one line in the root that
   states the rule itself, not only its topic, and name the child in `needs:` of each branch
   that rests on the detail.

Then write, naming the node or nodes:

```bash
python3 ~/.agent-configs/bin/checkpoint.py write --project <project> --node cache-design --node rollout <<'EOF'
## Checkpoint — YYYY-MM-DD HH:MM (one-line topic)

**CWD:** /path/to/repo

### Current Goal
[what you were in the middle of — one or two lines]

### Progress
[only what is in flight and not yet in a node: an uncommitted change, a job still running]

### Open / Blocked
[what the next session must do first]
EOF
```

The entry holds nothing the nodes hold: no `### User Intent`, no recap of the topic. The
write refuses without `--node`, tells you when a named node was not touched since the last
checkpoint, and lists the user's messages since then that no node cites. Read that list: a
decision, a constraint or a want that outlives the session must be filed (step 2), which you
can still do after the write, since a rebuild reads the nodes as they are then; a yes, a
go-ahead or a question needs nothing.

**Reading.** `vault_checkpoint(project=…)` returns the whole rebuild for the nodes the
checkpoint names: each node on the path from the root, what is settled in the nodes they
`needs:`, the user's words those nodes cite without quoting, what was in flight, the messages the last writer left unfiled (a line each,
for a second look) and what the user typed since. Do not also read the node files, and there
is no Rebuild List to follow. To pick up a different topic,
`vault_checkpoint(project=…, node="<id>")` (several ids separated by commas are rebuilt
together, the path they share printed once); to see one cited piece whole, with the message
it answered, `items="23, 2026-03-04 14:21"`.

**What the user has not read.** The mark says one thing: the user has not read this wording.
It gives a line no less weight and its absence no more. Of two statements that contradict, the
one from the later source is the correct one, whether or not either was confirmed. The user
decides from these lines, so a line must say what is true of the work now:
- a newer statement of theirs contradicts a line: replace the line (do not add a second one),
  quote and cite the new message, say what it replaces, and mark it *unconfirmed*;
- the work has moved away from what a line says, confirmed or not: rewrite it and mark it again.
So the unconfirmed lines are exactly what changed since the user last looked, and they read
those, never the files: `python3 ~/.agent-configs/bin/checkpoint.py unconfirmed --project <p>`
prints them as one numbered list (`--page` writes it to `projects/<p>/unconfirmed.md` for
reading in Obsidian when it is long). Show it; on their word, `checkpoint.py confirm --project
<p> --list <id> [--except "3, 17"]` clears the marks. It refuses if a line changed since the
list was printed. Never remove a mark by hand, and never confirm a list they were not shown.

**When a rebuild lacked something** the user had to tell you again, file it in its node and
record the miss, so that whether this way of working holds up is counted and not guessed:
`python3 ~/.agent-configs/bin/checkpoint.py miss --project <p> --node <id> "what was missing"`.
`checkpoint.py trial --project <p>` prints the totals.

## Writing (projects without a node tree) — one call, not four

Pipe the entry body to `checkpoint.py write`. It appends, carries the intent ledger
forward, trims to the last 5, and snapshots the entry to the timeline (the newest file in `timeline/`) in one process:

```bash
cat <<'EOF' | python3 ~/.agent-configs/bin/checkpoint.py write --project <project>
## Checkpoint — YYYY-MM-DD HH:MM (one-line topic)

**CWD:** /path/to/working/directory

### Intent delta
Delta mode: one `- [date] statement — source: "quote"` per new thing the user said;
ids and carry-forward are automatic. (Legacy mode: `### User Intent`, numbered,
verbatim, new items only — the previous ledger is carried forward automatically.)

### Current Goal
What the ledger adds up to right now. One short paragraph. If the goal has drifted
from the original ask, say so and say why — the drift is itself intent.

### Progress
What's done and how it was done, by pointing: the commit, note or file that holds a
detail, not the detail restated. Mark remaining steps [ ] and completed ones [x].

### Key Decisions
Decisions made and WHY. Future you needs the rationale, not just the choice.
Attribute each one — user's call, or yours.

### Ruled Out
Approaches tried or proposed and abandoned, with the reason and who killed them.
This is what stops the next agent from cheerfully re-proposing a dead end.

### Rebuild List
The ordered recipe for re-learning this context, scoped to the CURRENT task — never
"read all linked files". For each item say what it gives you and which part to read:
- `vault_checkpoint(project=<p>)` — this entry
- the intent note sections the task touches (`## Decided` items by number, `## Open`)
- vault notes by key, most load-bearing first, with the section or line range
- source files to read, with what to look for in each
- commands to run to see current state (test suite, git log, a query)
- docs for running things (scripts, campaigns) the next step needs
- what NOT to redo, because it's already settled above

### Open / Blocked
Anything unresolved, waiting on the user, or stuck. "None" if clear.
EOF
```

**Do not** append with `cat >>`, a heredoc, `Edit`, or an in-place patch. That is how
the 2026-09-20/21 checkpoints lost the ledger: three entries were appended by hand,
each with "items 1–48 are in the earlier checkpoint" where the ledger should have been,
and the next session — which reads only the newest entry — acted without them. A
hand-written entry also lacks the `---CHECKPOINT---` separator, so the parser folds it
into the previous record. If it happens anyway, `checkpoint.py repair --project <p>`
inserts the separators and splices the dropped ledger back; the PostToolUse hook on the
shell tool runs it automatically, and `vault_checkpoint` prints a **LEDGER GAP** banner
with the missing items until the file is repaired.

**Do not** read the file first, append with Edit, then re-read and rewrite to trim.
That is four full-context round trips for work that needs no model decision between
the steps: the body is already written, "keep the last 5" is a fixed rule, and the
timeline digest is derived from the body. The file work costs microseconds either
way — the turns are the entire cost. One call.

An entry's own sections (everything but the intent record) must stay under **8,000
characters**; a longer one is refused, because every later session reads it in full. Say
less and point at what holds the rest.

Omit `--project` to write the unscoped `agent/working-context.md`. `--keep N`
changes the retention count; `--no-timeline` skips the timeline snapshot;
`--no-carry` suppresses the automatic intent carry-forward (you almost never want
this — use it only when you are deliberately rewriting the ledger in full).

Keep the section names above verbatim. `bin/checkpoint.py` derives the timeline's
digest by matching `### Current Goal`, `### Progress`, `### Key Decision` and
`### Open` as literal prefixes; renaming them degrades every future timeline entry
to "(no notable details)".

## Reading — `vault_checkpoint`, and what to do when you can't see it

The callable id is **`mcp__vault-mcp__vault_checkpoint`**. `vault_checkpoint` is the
short name this doc uses; it is not the string your tool list holds. A host that defers
MCP schemas advertises only the prefixed name, so a search for the short one comes back
empty — that is the tool being unfetched, not absent. Fetch its schema
(`ToolSearch("select:mcp__vault-mcp__vault_checkpoint")`), then call it.

    mcp__vault-mcp__vault_checkpoint(project="<project>")  →  latest checkpoint, verbatim
                                                              (a tree project: the topic's rebuild)

- `n=3` for the last three, `n=0` for all
- `headers=true` for a one-line-per-checkpoint index
- omit `project` for `agent/working-context.md`

**If the tool is genuinely unavailable here, fall back to Bash — never to `Read`.**
Same parser, same output, pre-approved, no MCP required:

```bash
python3 ~/.agent-configs/bin/checkpoint.py read --project <project> -n 1
```

`-n` mirrors the tool's `n`. `--headers` mirrors `headers=true` but applies `-n` first,
so pass `-n 0 --headers` to get the tool's whole-file index rather than one line.

The two things to avoid are `Read`-ing the whole `working-context.md` — it carries a
hand-maintained preamble and up to 5 entries you did not ask for — and delegating the
read to a subagent, whose summary paraphrases away the file paths, flag names and
error strings that are the reason to keep a checkpoint at all. **Never delegate a
checkpoint read.** The intent ledger is verbatim user language; a subagent hands you
its gist, which is exactly the thing the ledger exists to prevent.

## Acting on a checkpoint you just read

In a tree project the rebuild is complete as returned: the settled lines of the nodes are
binding, and the list of messages left unfiled is yours to check. In delta mode read the
intent note's sections the task touches and the pending `### Intent delta`. In legacy ledger
mode: work the Rebuild List before you touch anything. Then re-read `### User Intent` and
treat every item as still binding unless the user has since said otherwise — a
constraint from item 3 is not stale just because item 17 is more recent. If the
current request appears to contradict a ledger item, surface the conflict rather than
silently picking one.

## Where It Goes

**Per-project:** `~/obsidian_notes/projects/<project>/working-context.md`

Determine the project from your CWD or the task at hand. Match against existing
vault project folders — `~/ECE_8893_FPGA/` → `--project ece8893-fpga`. A project
folder and conformant frontmatter are created if absent.

**Fallback:** no project match → omit `--project` (writes `agent/working-context.md`).

## Rules

- **One call.** See above.
- **Legacy ledger mode only: the ledger is verbatim.** Quote the user. Never compress
  their words into yours.
- **Legacy ledger mode only: new intent items every time.** If the user said anything
  specifying, correcting, constraining, or rejecting since the last checkpoint, it goes
  in the ledger. A checkpoint with no new intent items after a conversational session is
  a checkpoint that lost something. (Delta mode has the durability test above; a tree
  project files statements in nodes and writes no ledger items.)
- **Be exact, by pointing.** Name the file, function, commit or note that holds a detail,
  and quote an error string or a number only when nothing else holds it. The entry's own
  sections are capped at 8,000 characters.
- **A few minutes, not thirty seconds.** The old version of this skill said 30 seconds;
  that produced checkpoints that recorded state and lost intent. The ledger carries
  forward for free, so the recurring cost stays small — spend the time on the new items.
- **The preamble is yours.** Prose above the first `---CHECKPOINT---` (mission, current
  goal, status) is hand-maintained and never touched by trimming. Edit it directly
  when the project's direction changes — that is a direction-class write, so it needs
  user approval per the vault write policy. (The rule against editing the file by hand
  is about checkpoint ENTRIES, which only `checkpoint.py write` may add.)

## How the pieces fit

`bin/checkpoint.py` owns the `---CHECKPOINT---` format — parsing, trimming, the intent
carry-forward, the ledger-gap check on read, `repair`, and the 2-line timeline digest —
and is the only implementation of it.
`hooks/update-timeline.sh` calls it so checkpoints still written with the Write/Edit
tools also reach the timeline; `vault_checkpoint` calls it to read.

`working-context.md` is a circular buffer of 5; the timeline (`timeline/`, a new file every 20,000 characters) is append-only and keeps
a 2-line digest of every checkpoint ever written. **Neither is a durable store of
intent on its own** — the digest is far too lossy, and the buffer drops the 6th-oldest
entry. Intent survives because the ledger is carried forward into the newest entry,
which is the one that is always present. That is why a ledger dropped from a checkpoint
must be spliced back (`repair` does it) before the older entries that still hold it are
trimmed away. In a tree project the nodes and the message log hold what the user said.
