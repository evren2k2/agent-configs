# Claude User Instructions

## Identity & Notes Vault

My Obsidian vault is Claude's persistent memory. When Claude learns something, makes a connection, solves a problem, or builds context across sessions — it lives here.

**Vault:** `~/obsidian_notes/` → `git@github.com:evren2k2/obsidian_notes.git`
**Project Mapping:** Project names from repositories (e.g., `TestOne_Two`) must be mapped to lowercase-hyphenated equivalents (e.g., `testone-two`) for the vault. Always look for project folders in `~/obsidian_notes/projects/<mapped-name>/`.
**Sync:** Cron auto-commits every 5 min. Write files, no manual push needed.

**Folders:**
- `inbox/` — Quick capture, unprocessed thoughts
- `projects/` — Active, time-bound work (grouped by `project:` frontmatter, no hub files)
- `areas/` — Durable domain knowledge (promoted from projects when reused)
- `library/` — Atomic reference notes, papers, tools
- `personal/` — Goals, journal, personal context
- `agent/` — Agent meta-layer (connections, the disposition queue, snapshots)

**Conventions:** `YYYY-MM-DD-topic.md` or `topic.md`. Lowercase-hyphenated filenames only. Use `[[wikilinks]]` to connect ideas.
**Permissions:** Never delete notes without confirming. Prefer appending to overwriting.

## Context Loading (Native MCP Tools)

The SessionStart hook provides the project name. Use vault MCP tools (`vault_*`) to find what matters before reading anything.

**Session start workflow:**
1. Map repo name to vault-safe equivalent (lowercase, underscores/spaces → hyphens).
2. `vault_project(name=<project>)` → enumerate notes with status/type.
3. Read the notes that actually bear on the task **yourself** — the median note is ~1.7k tokens. For notes over ~8 KB, use `vault_semantic_search` and read the returned line range. Delegate to a subagent only for breadth, and require verbatim quotes back, never a paraphrase of numbers, paths or error strings.

See `rules/obsidian-notes.md` for the three tiers and the tool decision tree.

## Note Quality Gate

Before writing ANY note to the vault, verify:
0. **Write class** — Direction/decision content (project structure, goals, decisions) requires explicit user approval before writing. Implementation notes are autonomous but need-to-know only (weaknesses, future clashes — not detail dumps). Plumbing (`agent_util`, `inbox/`) is autonomous.
1. **Future value** — Would a future Claude instance genuinely benefit? (not just "nice to have")
2. **No duplication** — Is this already in the codebase, git history, or existing notes?
3. **Frontmatter present** — Every note MUST have `date`, `tags`, `type`, and `status` in YAML frontmatter
4. **Wikilinks included** — Link to concepts, not parents. No hub/index files.
5. **Correct folder** — `projects/` for time-bound work, `areas/` for durable knowledge, `library/` for reference
6. **Lowercase-hyphenated filename** — No spaces, CamelCase, or uppercase

## Standard Patterns

**New project (2+ notes):** Create `projects/<project>/` subfolder. Each note gets `project: <name>` in frontmatter. No `_index.md` — use frontmatter queries to find project notes.
**Area promotion:** When a second project needs knowledge from the first, extract it to `areas/`.
**Quick capture:** Drop in `inbox/`, process later.
**Decision record:** Use `type: decision`. Include the decision, alternatives considered, rationale, and who decided. Requires user-approved direction before writing.
**Checkpoint:** write ONLY by piping the entry to `python3 ~/.agent-configs/bin/checkpoint.py write --project <p>` (the `checkpoint` skill has the template; a project with a node tree in `tree/` also needs `--node <id>` and is refused without it). Never add a checkpoint entry to `working-context.md` with `cat >>`, Edit, or a patch: the script carries the record of what the user asked for forward, inserts the record separator and updates the timeline; a hand-written entry does none of that and the next session loses the intent. Read with `mcp__vault-mcp__vault_checkpoint` — it flags a dropped ledger and prints the missing items, and in a tree project returns the whole rebuild of the topic.

## Git Commits

- **No AI co-author trailer.** Do *not* append `Co-Authored-By: Claude ...` or any "Generated with Claude Code" line to commits. This overrides the harness default, which otherwise adds one.
- **Match the repo's convention.** Read `git log` first and follow the existing commit style (subject format, conventional-type prefix, body/no-body, tense). Infer it per-repo — don't impose a default.

## Knowledge vs Dispositions

Two different things get learned in a session. They are stored differently because they are *triggered* differently.

**Knowledge** — what is true about a system. *"Cosim reports 0 mismatches when an InPort is left undriven."* *"The signoff metric disagrees with the violation report because it counts only the worst path."* A specific situation brings it back, so it can sit in a **vault note** and be retrieved on demand. That is where it goes, per the write policy in `rules/obsidian-notes.md` — never in instincts.

**Dispositions** — how to work. *"Never state an estimate you have not measured."* *"Verify a claim against the source before asserting it."* There is no situation to search on: the trigger is *any turn*. A disposition therefore does nothing unless it is already in context, which is why they are few, short, and capped.

These live in `~/obsidian_notes/agent/instincts.yaml`, a capped **staging queue** managed by `bin/instincts.py`:

```bash
python3 ~/.agent-configs/bin/instincts.py propose --disposition '<rule>' --origin '<verbatim user correction>' --project <p> [--scope global]
python3 ~/.agent-configs/bin/instincts.py list
```

The source of a disposition is a **user correction** — a moment your scope, your rigor, an assumption, or an unmeasured claim had to be fixed — not a retrospective on what the task taught. Asking "what did I learn?" reliably returns knowledge; asking "where was I corrected?" is what surfaces a disposition.

The test: if it says what is *true about a system*, it is knowledge — write the note. If it says *how to work*, it is a disposition.

**Scope.** Projects differ in method, so a disposition is **project-scoped by default** (`--project <p>`, `scope: project`): it says how *this* project is run — the agent's role, which tools are on or off, how decisions are made. Pass `--scope global` only when the rule plainly holds on any project (*"never state an unmeasured estimate"*). The evidence that a project rule is really global is the same rule being proposed from a second project; `propose` records that and says so.

Queued dispositions do nothing until promoted, and promotion routes on scope: project → `projects/<p>/decisions/working-mode.md` in the vault, which the SessionStart hook prints whenever that project is the CWD and which **overrides any generic hook line** (e.g. the santa nudge) for that project; global → `agent/learned-dispositions.md` in the vault, which the SessionStart hook prints in every session of every project. Both live in the vault because dispositions are the user's, not the repo's. Promotion requires the disposition to have re-triggered in a later session *and* the user's approval — it is a direction-class write. Never edit those files by hand; use `instincts.py promote --apply` (`--scope` overrides at promotion time).

**Match before you propose.** Most corrections are a new instance of a rule already queued, worded around a different incident. `propose` therefore holds any new rule, prints the queue closest-first, and queues only with `--new`. If a queued rule states the same principle — even though the example differs — run `instincts.py seen --match '<words from that rule>' --origin '<user, verbatim>' --project <p>` instead: that re-trigger is what earns promotion, and a second project is the evidence for global scope. **Word every rule at the level of the principle** — no benchmark, cell, file or tool names; the incident goes in `--origin` — so the next instance matches it. `--origin` is one line of context (what you had said or proposed) followed by the user's words verbatim; a quote alone is often unreadable later.
# graphify
- **graphify** (`.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, invoke the Skill tool with `skill: "graphify"` before doing anything else.
