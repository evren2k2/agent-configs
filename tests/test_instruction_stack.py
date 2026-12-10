"""Regression tests for the instruction stack — Claude Code AND agy (antigravity).

These guard three fixes that live in prose and config rather than in code, and so
have no other safety net:

  1. Global instructions must not be double-injected. A file at <repo>/.claude/CLAUDE.md
     is read by Claude Code as PROJECT memory while its installed copy at
     ~/.claude/CLAUDE.md is read as USER memory — the same ~1.6k tokens twice on
     every request whenever the CWD is this repo. The managed source is therefore
     named instructions.md.
  2. The vault read policy is three tiers (read relevant notes yourself; line-range
     reads for large notes; delegate breadth only, with verbatim quotes back). The
     retired blanket rule said never to read vault notes directly and to accept a
     ~25-line subagent summary, and it contradicted itself two paragraphs later.
  3. Claude and agy must not drift. The agy mirrors are copies; nothing but a test
     notices when one side is updated and the other is not.
  4. A tool that exists is not a tool an agent can find. Every mention of
     vault_checkpoint used the bare short name while the callable id is prefixed
     with the server, so in a host that defers MCP schemas the lookup returned
     nothing and the agent fell back to a Read of working-context.md.

Run from repo root:
    py -3 -m unittest tests.test_instruction_stack -v
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

CLAUDE_INSTRUCTIONS = REPO / ".claude/instructions.md"
CLAUDE_RULES = REPO / ".claude/rules/obsidian-notes.md"
CLAUDE_CHECKPOINT = REPO / ".claude/skills/checkpoint/SKILL.md"
CLAUDE_SETTINGS = REPO / ".claude/settings.json"

AGY = REPO / ".antigravity/plugins/obsidian"
AGY_RULES = AGY / "skills/obsidian-vault-rules/SKILL.md"
AGY_CHECKPOINT = AGY / "skills/checkpoint/SKILL.md"
AGY_MCP = AGY / "mcp_config.json"

SESSION_START = REPO / "hooks/session-start.sh"

# The id an agent must actually call. The short name `vault_checkpoint` is prose;
# a host that defers MCP schemas lists only this string.
QUALIFIED_ID = "mcp__vault-mcp__vault_checkpoint"

# Phrasings the three-tier policy replaced. Any reappearance is a regression:
# each one tells the agent to hand a fidelity read to a summarizer.
RETIRED = [
    "never ingest full notes directly",
    "Do NOT read full vault notes directly",
    "don't pull full notes into main context",
    "~25-line summary",
    "Spawn Explore subagent",
    "returns ~25-line summary only",
]


def instruction_files() -> list[Path]:
    """Every markdown file that ends up in an agent's context."""
    out = [CLAUDE_INSTRUCTIONS, CLAUDE_RULES]
    out += sorted((REPO / ".claude/rules").glob("*.md"))
    out += sorted((REPO / ".claude/skills").rglob("*.md"))
    out += sorted((REPO / ".antigravity/plugins").rglob("*.md"))
    return sorted(set(p for p in out if p.is_file()))


class DoubleInjectionTests(unittest.TestCase):
    """Fix 1 — the managed source must sit outside the auto-injected filename."""

    def test_repo_has_no_dot_claude_claude_md(self):
        stray = REPO / ".claude/CLAUDE.md"
        self.assertFalse(
            stray.exists(),
            "<repo>/.claude/CLAUDE.md is injected as project memory on top of its "
            "installed copy at ~/.claude/CLAUDE.md — the managed source belongs at "
            ".claude/instructions.md",
        )

    def test_managed_source_exists(self):
        self.assertTrue(CLAUDE_INSTRUCTIONS.is_file())
        self.assertIn("Identity & Notes Vault", CLAUDE_INSTRUCTIONS.read_text(encoding="utf-8"))

    def test_agentcfg_installs_instructions_md_as_claude_md(self):
        src = (REPO / "bin/agentcfg").read_text(encoding="utf-8")
        line = next(l for l in src.splitlines() if l.startswith("MD_FILES"))
        self.assertIn('".claude/instructions.md"', line)
        self.assertIn('".claude/CLAUDE.md"', line)      # destination is unchanged
        self.assertLess(line.index("instructions.md"), line.index('HOME / ".claude/CLAUDE.md"'),
                        "source must be instructions.md, destination ~/.claude/CLAUDE.md")

    def test_project_claude_md_stays_small(self):
        """<repo>/CLAUDE.md is legitimately project memory; keep it a pointer, not a
        second copy of the global instructions."""
        text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertLess(len(text), 2000, "project CLAUDE.md is growing into a duplicate")

    def test_stale_note_hook_still_watches_the_renamed_source(self):
        hook = (REPO / "hooks/detect-stale-notes.sh").read_text(encoding="utf-8")
        self.assertIn(".claude/instructions.md", hook)


class RetiredPhrasingTests(unittest.TestCase):
    """Fix 2 — the blanket delegate-everything rule must not come back anywhere."""

    def test_no_instruction_file_carries_retired_phrasing(self):
        offenders = []
        for path in instruction_files():
            text = path.read_text(encoding="utf-8")
            for phrase in RETIRED:
                if phrase.lower() in text.lower():
                    offenders.append(f"{path.relative_to(REPO)}: {phrase!r}")
        self.assertEqual(offenders, [], "retired read-policy phrasing reappeared:\n" +
                         "\n".join(offenders))

    def test_rules_do_not_contradict_themselves_on_direct_reads(self):
        """The old file said 'Do NOT read full vault notes directly' in one section
        and 'Read them directly' in another. Assert only the permissive form."""
        for path in (CLAUDE_RULES, AGY_RULES):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)do\s+not\s+read\s+full\s+vault\s+notes",
                                f"{path.relative_to(REPO)} still forbids direct reads")


class ThreeTierPolicyTests(unittest.TestCase):
    """Fix 2 — both stacks must state all three tiers and the no-paraphrase rule."""

    def _rules(self):
        return {"claude": CLAUDE_RULES, "agy": AGY_RULES}

    def test_all_three_tiers_present_in_both_stacks(self):
        for stack, path in self._rules().items():
            text = path.read_text(encoding="utf-8")
            for tier in ("Tier 1", "Tier 2", "Tier 3"):
                self.assertIn(tier, text, f"{stack} rules missing {tier}")

    def test_tier_3_requires_verbatim_quotes_not_a_summary(self):
        for stack, path in self._rules().items():
            text = path.read_text(encoding="utf-8")
            self.assertIn("verbatim quotes", text, f"{stack} rules do not demand verbatim quotes")
            self.assertIn("does not compress", text, f"{stack} rules do not say the subagent routes")

    def test_no_paraphrase_rule_present_in_both_stacks(self):
        for stack, path in self._rules().items():
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?i)never paraphrase a number",
                             f"{stack} rules missing the no-paraphrase rule")

    def test_semantic_search_is_named_as_the_large_note_path(self):
        for stack, path in self._rules().items():
            text = path.read_text(encoding="utf-8")
            self.assertIn("read just that range", text,
                          f"{stack} rules do not route large notes through line ranges")

    def test_session_start_workflow_tells_the_agent_to_read_itself(self):
        text = CLAUDE_INSTRUCTIONS.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?i)read the notes that actually bear on the task")
        self.assertIn("vault_semantic_search", text)


class CheckpointWiringTests(unittest.TestCase):
    """Fix 3 — one parser, a one-call write, and a read tool both stacks can see."""

    def test_agy_and_claude_checkpoint_skills_are_identical(self):
        self.assertEqual(
            CLAUDE_CHECKPOINT.read_text(encoding="utf-8"),
            AGY_CHECKPOINT.read_text(encoding="utf-8"),
            "the agy checkpoint skill has drifted from the Claude one",
        )

    def test_checkpoint_skills_teach_the_one_call_write(self):
        for path in (CLAUDE_CHECKPOINT, AGY_CHECKPOINT):
            text = path.read_text(encoding="utf-8")
            self.assertIn("checkpoint.py write", text)
            self.assertIn("vault_checkpoint", text)
            self.assertNotRegex(
                text, r"(?i)read the file back.*split on",
                f"{path.relative_to(REPO)} still prescribes the read-append-reread-rewrite dance",
            )

    def test_vault_checkpoint_is_exposed_by_the_mcp_server(self):
        src = (REPO / "bin/vault-mcp.py").read_text(encoding="utf-8")
        self.assertIn('"name": "vault_checkpoint"', src)
        self.assertIn('if name == "vault_checkpoint"', src)
        self.assertIn("def tool_checkpoint", src)

    def test_vault_checkpoint_answers_before_the_index_loads(self):
        """It reads one known file; paying for an index build would be waste."""
        src = (REPO / "bin/vault-mcp.py").read_text(encoding="utf-8")
        dispatch = src.index('if name == "vault_checkpoint"')
        ensure = src.index("idx = self.ensure_index()")
        self.assertLess(dispatch, ensure)

    def test_vault_checkpoint_is_preapproved_for_claude(self):
        allow = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))["permissions"]["allow"]
        self.assertIn("mcp__vault-mcp__vault_checkpoint", allow)
        self.assertTrue(any("checkpoint.py" in rule for rule in allow),
                        "the checkpoint script is not pre-approved for Bash")

    def test_agy_reaches_the_same_mcp_server(self):
        """agy gets vault_checkpoint for free, but only while it registers vault-mcp."""
        cfg = json.loads(AGY_MCP.read_text(encoding="utf-8"))
        self.assertIn("vault-mcp", cfg["mcpServers"])

    def test_both_stacks_advertise_the_tool_in_their_rules(self):
        for path in (CLAUDE_RULES, AGY_RULES):
            text = path.read_text(encoding="utf-8")
            self.assertIn("vault_checkpoint", text,
                          f"{path.relative_to(REPO)} does not mention vault_checkpoint")
            self.assertIn("Six native MCP tools", text,
                          f"{path.relative_to(REPO)} still says five tools")


class CheckpointDiscoveryTests(unittest.TestCase):
    """The reported failure: the server exposed vault_checkpoint, the permission
    allowed it, both stacks named it — and an agent still could not call it,
    because every mention used the bare short name while the callable id is
    prefixed with the server (`mcp__vault-mcp__`). A host that defers MCP schemas
    advertises only the prefixed form, so looking up the short name finds nothing
    and the agent degrades to a Read of working-context.md — exactly what the
    skill forbids without naming an alternative.

    CheckpointWiringTests asserts the tool EXISTS. These assert an agent can FIND
    it, and has somewhere to go when it cannot."""

    STACKS = {"claude": CLAUDE_CHECKPOINT, "agy": AGY_CHECKPOINT}
    RULES = {"claude": CLAUDE_RULES, "agy": AGY_RULES}

    def test_checkpoint_skills_give_the_qualified_tool_id(self):
        for stack, path in self.STACKS.items():
            self.assertIn(QUALIFIED_ID, path.read_text(encoding="utf-8"),
                          f"{stack} checkpoint skill names only the short "
                          f"`vault_checkpoint`, which resolves to nothing in a "
                          f"host that defers MCP schemas")

    def test_rules_explain_that_short_names_are_shorthand(self):
        """The rules table lists six short names. Without this note an agent reads
        that table as a list of callable ids."""
        for stack, path in self.RULES.items():
            text = path.read_text(encoding="utf-8")
            self.assertIn("mcp__vault-mcp__", text,
                          f"{stack} rules never show the prefixed form")
            self.assertRegex(text, r"(?i)unfetched, not missing",
                             f"{stack} rules do not tell the agent an unresolved "
                             f"short name means the schema is unfetched")

    def test_both_stacks_name_the_bash_fallback(self):
        """`Read` and a subagent are both forbidden for this read. Something has to
        be permitted when the tool is unavailable, or the agent picks a forbidden
        path anyway."""
        for group in (self.STACKS, self.RULES):
            for stack, path in group.items():
                text = path.read_text(encoding="utf-8")
                self.assertIn("checkpoint.py read", text,
                              f"{path.relative_to(REPO)} forbids Read/subagent for "
                              f"checkpoints without naming the Bash fallback")

    def test_the_documented_fallback_is_pre_approved(self):
        """A fallback that triggers a permission prompt is not a fallback."""
        allow = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))["permissions"]["allow"]
        prefixes = [r[len("Bash("):-len(":*)")] for r in allow
                    if r.startswith("Bash(") and r.endswith(":*)")]
        cmd = "python3 ~/.agent-configs/bin/checkpoint.py read --project demo"
        self.assertTrue(any(cmd.startswith(p) for p in prefixes),
                        f"no allow-rule prefix in {prefixes} covers {cmd!r}")

    def test_session_start_advertises_the_prefixed_form(self):
        """First thing in context every session — the one place a name is certain
        to be seen before the agent needs it."""
        hook = SESSION_START.read_text(encoding="utf-8")
        self.assertIn("mcp__vault-mcp__", hook)
        self.assertIn("checkpoint.py read", hook,
                      "the hook offers no fallback next to the tool it advertises")

    def test_session_start_mentions_checkpoints_only_when_one_exists(self):
        """The hook runs on every session start; an unconditional extra line would
        be a permanent token cost for projects that have never checkpointed."""
        hook = SESSION_START.read_text(encoding="utf-8")
        self.assertRegex(
            hook,
            r'if \[ -f "\$VAULT/projects/\$MATCHED_PROJECT/working-context\.md" \]',
            "the checkpoint hint is not gated on the file existing")

    def test_session_start_prints_global_dispositions_only_when_the_vault_has_them(self):
        """Global dispositions live in the vault and reach every session through this
        print; no vault, or no note, must mean no line."""
        import subprocess, tempfile
        with tempfile.TemporaryDirectory() as home:
            def run():
                return subprocess.run(["bash", str(SESSION_START)], cwd=home, text=True,
                                      capture_output=True, env={"HOME": home, "PATH": "/usr/bin:/bin"}).stdout
            self.assertNotIn("LEARNED DISPOSITIONS", run())          # no vault at all
            note = Path(home) / "obsidian_notes/agent/learned-dispositions.md"
            note.parent.mkdir(parents=True)
            note.write_text("---\ndate: 2026-10-07\n---\n\n# Learned dispositions\n", encoding="utf-8")
            self.assertNotIn("LEARNED DISPOSITIONS", run())          # note with no entries
            note.write_text(note.read_text() + "\n- **measure first**\n  <sub>provenance</sub>\n",
                            encoding="utf-8")
            out = run()
            self.assertIn("LEARNED DISPOSITIONS", out)
            self.assertIn("- **measure first**", out)
            self.assertNotIn("provenance", out)

    def test_keepalive_line_is_claude_only(self):
        """agy has no cron tool; if it ever runs this hook it must not be told to ping."""
        import subprocess, tempfile
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin"}
            run = lambda e: subprocess.run(["bash", str(SESSION_START)], cwd=home, text=True,
                                           capture_output=True, env=e).stdout
            self.assertNotIn("cache-keepalive", run(env))
            self.assertIn("cache-keepalive", run({**env, "CLAUDECODE": "1"}))

    def test_no_stack_still_claims_the_tools_need_no_lookup(self):
        """'always active' next to a bare short name is the premise that failed."""
        for stack, path in self.RULES.items():
            text = path.read_text(encoding="utf-8")
            if "always active" in text:
                self.assertIn("mcp__vault-mcp__", text,
                              f"{stack} rules say the tools are 'always active' but "
                              f"never show the id that makes that true")


class SkillMirrorTests(unittest.TestCase):
    """Fix 3, generalized — a skill installed for Claude and for agy is one skill.
    Nothing but a test notices when a change lands on one side only.

    VERBATIM_MIRRORS are the pairs that must stay byte-identical. HOST_ADAPTED are
    the pairs that legitimately differ, and only because agy names its host tools
    differently (`Bash` -> `run_shell_command`, `Read` -> `read_file`, `Grep` ->
    `grep`) or points at a skill where Claude points at a file path. Those are
    checked for equal shape instead, so a real edit to one side still shows up."""

    CLAUDE_SKILLS = REPO / ".claude/skills"
    PLUGINS = REPO / ".antigravity/plugins"

    VERBATIM_MIRRORS = {
        "architect-interview": "general",
        "compose-docs": "general",
        "paper-outline": "general",
        "isscc-figure": "general",
        "paper-draft": "general",
        "checkpoint": "obsidian",
        "project-archaeology": "obsidian",
        "graphify": "graphify",
    }
    HOST_ADAPTED = {
        "santa-method": "general",
        "obsidian-audit": "obsidian",
        "obsidian-notes": "obsidian",
    }
    # A skill added to one stack must be mirrored or listed here with a reason.
    # cache-keepalive: drives CronCreate and Anthropic's prompt-cache TTL, neither of
    # which agy has; session-start.sh only advertises it when $CLAUDECODE is set.
    CLAUDE_ONLY: set = {"cache-keepalive"}

    def _pair(self, skill, plugin):
        return (self.CLAUDE_SKILLS / skill / "SKILL.md",
                self.PLUGINS / plugin / "skills" / skill / "SKILL.md")

    def test_every_claude_skill_is_accounted_for(self):
        """A new skill added to one stack only is the failure this catches."""
        known = set(self.VERBATIM_MIRRORS) | set(self.HOST_ADAPTED) | self.CLAUDE_ONLY
        on_disk = {d.name for d in self.CLAUDE_SKILLS.iterdir() if (d / "SKILL.md").is_file()}
        self.assertEqual(on_disk - known, set(),
                         "skill(s) exist for Claude but are not classified here — "
                         "mirror them into an agy plugin, or add to CLAUDE_ONLY")
        self.assertEqual(known - on_disk - self.CLAUDE_ONLY, set(),
                         "classified skill(s) no longer exist under .claude/skills")

    def test_verbatim_mirrors_are_byte_identical(self):
        for skill, plugin in self.VERBATIM_MIRRORS.items():
            claude, agy = self._pair(skill, plugin)
            with self.subTest(skill=skill):
                self.assertTrue(agy.is_file(), f"{skill} is not installed for agy ({agy})")
                self.assertEqual(claude.read_text(encoding="utf-8"),
                                 agy.read_text(encoding="utf-8"),
                                 f"the agy copy of {skill} has drifted from the Claude one")

    def test_graphify_references_are_mirrored_too(self):
        """graphify's SKILL.md loads files from references/; an agy copy without them
        would route the agent to documents that are not there."""
        c = self.CLAUDE_SKILLS / "graphify" / "references"
        a = self.PLUGINS / "graphify" / "skills" / "graphify" / "references"
        self.assertEqual(sorted(p.name for p in c.iterdir()), sorted(p.name for p in a.iterdir()))
        for p in c.iterdir():
            with self.subTest(ref=p.name):
                self.assertEqual(p.read_bytes(), (a / p.name).read_bytes())

    def test_graphify_plugin_registers_the_mcp_server_for_agy(self):
        cfg = json.loads((self.PLUGINS / "graphify" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("graphify", cfg["mcpServers"])
        self.assertIn("graphify-out/graph.json", json.dumps(cfg))

    def test_host_adapted_mirrors_keep_the_same_shape(self):
        """These differ only in host tool names, so their headings must still match."""
        for skill, plugin in self.HOST_ADAPTED.items():
            claude, agy = self._pair(skill, plugin)
            with self.subTest(skill=skill):
                heads = [tuple(l for l in p.read_text(encoding="utf-8").splitlines()
                               if l.startswith("#")) for p in (claude, agy)]
                self.assertEqual(heads[0], heads[1],
                                 f"{skill} headings diverged — that is content drift, "
                                 f"not a host-tool rename")

    def test_every_skill_declares_name_and_description(self):
        """Both hosts route on the frontmatter description; without it a skill is
        installed but never surfaced — the same class of bug as an unfindable tool."""
        for path in sorted(self.CLAUDE_SKILLS.glob("*/SKILL.md")) + \
                sorted(self.PLUGINS.glob("*/skills/*/SKILL.md")):
            with self.subTest(skill=str(path.relative_to(REPO))):
                lines = path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines[0], "---", "SKILL.md must open with frontmatter")
                end = lines.index("---", 1)
                fm = "\n".join(lines[1:end])
                self.assertRegex(fm, r"(?m)^name: \S+")
                self.assertRegex(fm, r"(?m)^description: \S+")

    def test_skill_dir_names_are_lowercase_hyphenated(self):
        for path in sorted(self.CLAUDE_SKILLS.glob("*/SKILL.md")) + \
                sorted(self.PLUGINS.glob("*/skills/*/SKILL.md")):
            name = path.parent.name
            with self.subTest(skill=name):
                self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")

    def test_skill_dir_matches_its_declared_name(self):
        """agentcfg symlinks by DIRECTORY name; the host routes on the frontmatter
        `name`. If they disagree the skill is invoked under a name that is not the
        one installed."""
        for path in sorted(self.CLAUDE_SKILLS.glob("*/SKILL.md")) + \
                sorted(self.PLUGINS.glob("*/skills/*/SKILL.md")):
            declared = re.search(r"(?m)^name:\s*(\S+)", path.read_text(encoding="utf-8"))
            with self.subTest(skill=path.parent.name):
                self.assertIsNotNone(declared)
                self.assertEqual(declared.group(1), path.parent.name)


class LedgerDefenceTests(unittest.TestCase):
    """2026-09-20/21: three rtlgen checkpoints were appended with `cat >>` instead of
    `checkpoint.py write`, so the intent ledger was replaced by a pointer and the next
    session lost every binding item. The invariant lived in a script nothing forced the
    agent to call. These pin the three defences: an always-loaded write rule, a reader
    that flags the gap, and a hook that repairs shell writes to working-context.md."""

    def test_the_write_rule_is_always_loaded_not_only_in_the_skill(self):
        text = CLAUDE_INSTRUCTIONS.read_text(encoding="utf-8")
        self.assertIn("checkpoint.py write", text)
        self.assertRegex(text, r"(?i)never add a checkpoint entry to `working-context.md` with `cat >>`")
        self.assertIn("--node <id>", text, "a tree project refuses the write without it; the always-loaded rule must say so")
        hook = SESSION_START.read_text(encoding="utf-8")
        self.assertIn("checkpoint.py write", hook)

    def test_reader_flags_a_dropped_ledger(self):
        src = (REPO / "bin/checkpoint.py").read_text(encoding="utf-8")
        for sym in ("def ledger_gap", "def render_read", "LEDGER GAP", "def repair_document", "def cmd_repair"):
            self.assertIn(sym, src)
        mcp = (REPO / "bin/vault-mcp.py").read_text(encoding="utf-8")
        self.assertIn("cp.render_read(", mcp, "the MCP tool must use the same renderer as the CLI")

    def test_repair_hook_is_bound_to_the_shell_tool_in_both_stacks(self):
        claude = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
        bash = [e for e in claude if e.get("matcher") == "Bash"]
        self.assertTrue(bash and any("repair-checkpoint.sh" in h["command"] for h in bash[0]["hooks"]))
        agy = json.loads((AGY / "hooks.json").read_text(encoding="utf-8"))["agent-configs"]["PostToolUse"]
        shell = [e for e in agy if e.get("matcher") == "run_command"]
        self.assertTrue(shell and any("repair-checkpoint.sh" in h["command"] for h in shell[0]["hooks"]))
        self.assertTrue((REPO / "hooks/repair-checkpoint.sh").is_file())

    def test_repair_hook_delegates_to_checkpoint_py(self):
        text = (REPO / "hooks/repair-checkpoint.sh").read_text(encoding="utf-8")
        self.assertIn("checkpoint.py\" repair", text)

    def test_working_mode_is_printed_at_session_start(self):
        hook = SESSION_START.read_text(encoding="utf-8")
        self.assertIn("decisions/working-mode.md", hook)
        for path in (CLAUDE_RULES, AGY_RULES):
            self.assertIn("working-mode.md", path.read_text(encoding="utf-8"),
                          f"{path.relative_to(REPO)} does not list working mode in the intent set")

    def test_session_start_surfaces_pending_promotions(self):
        """READY was only ever printed in the turn it happened; the hook must re-raise it."""
        hook = SESSION_START.read_text(encoding="utf-8")
        self.assertIn("instincts.py\" pending", hook)

    def test_dispositions_are_scoped_in_the_instructions(self):
        text = CLAUDE_INSTRUCTIONS.read_text(encoding="utf-8")
        self.assertIn("--scope global", text)
        self.assertIn("working-mode.md", text)
        reminder = (REPO / "hooks/reflect-reminder.txt").read_text(encoding="utf-8")
        self.assertIn("--scope", reminder)


class SingleParserTests(unittest.TestCase):
    """Fix 3 — the ---CHECKPOINT--- format must have exactly one implementation."""

    HOOKS = ("hooks/update-timeline.sh", "hooks/pre-compact.sh", "hooks/session-start.sh")

    def test_hooks_delegate_to_checkpoint_py(self):
        for rel in self.HOOKS:
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn("checkpoint.py", text, f"{rel} does not call the shared parser")

    def test_no_hook_reimplements_the_split(self):
        for rel in self.HOOKS:
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"re\.split\(.{0,10}---CHECKPOINT---",
                                f"{rel} re-implements the checkpoint split")
            self.assertNotRegex(text, r'grep\s+"\^## Checkpoint"',
                                f"{rel} re-implements the checkpoint header scan")

    def test_separator_matching_is_line_anchored(self):
        """Notes mention `---CHECKPOINT---` in prose; a substring split tears the
        hand-maintained preamble into entries that trimming then deletes."""
        src = (REPO / "bin/checkpoint.py").read_text(encoding="utf-8")
        self.assertRegex(src, r"SEP_RE\s*=\s*re\.compile\(r?\"\(\?m\)\^---CHECKPOINT---")
        self.assertIn("SEP_RE.split(text)", src)


class HookDeliveryTests(unittest.TestCase):
    """2026-12-09 — what a hook prints only counts if it reaches the model, and at what cost.

    Two measured defects. (1) Claude Code keeps a hook's output inline only up to 10,000
    characters per hook command; past that the model sees a 2 KB preview. rtlgen's
    session-start output was 12 KB, so the working mode never arrived unless the agent
    opened a file. (2) The reflection reminder rode on a Stop hook, whose
    additionalContext makes the model take another full-context turn every time.
    """

    CAP = 10_000

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.vault = self.home / "obsidian_notes"
        self.proj = self.vault / "projects/demo"
        (self.proj / "decisions").mkdir(parents=True)
        (self.vault / "agent").mkdir()
        (self.vault / "agent/learned-dispositions.md").write_text(
            "---\ndate: 2026-10-07\n---\n\n- **measure first**\n", encoding="utf-8")
        self.cwd = self.home / "src/demo"
        self.cwd.mkdir(parents=True)

    def env(self, claude=True):
        e = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "XDG_CACHE_HOME": str(self.home / "cache")}
        if claude:
            e["CLAUDECODE"] = "1"
        return e

    def start(self, *args, stdin="{}"):
        import subprocess
        return subprocess.run(["bash", str(SESSION_START), *args], input=stdin, text=True,
                              capture_output=True, cwd=str(self.cwd), env=self.env(), timeout=30).stdout

    def big_project(self):
        (self.proj / "decisions/working-mode.md").write_text(
            "# wm\n\n" + "".join(f"- **rule {i}** " + "x" * 600 + "\n" for i in range(40)), encoding="utf-8")
        (self.proj / "intent.md").write_text(
            "# I\n\n## What this is\n\n" + "A compiler. " * 150 + "\n\n## Decided\n- d\n", encoding="utf-8")

    # --- session start: two parts, each under the cap ---

    def test_claude_binds_both_parts_and_agy_the_whole(self):
        hooks = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"]
        cmds = [h["command"] for g in hooks["SessionStart"] for h in g["hooks"]]
        self.assertEqual([c.split("session-start.sh")[1].strip() for c in cmds], ["global", "project"],
                         "one command would put both parts under a single 10,000-character cap")
        agy = (AGY / "hooks.json").read_text(encoding="utf-8")
        self.assertIn("PreInvocation session-start.sh\"", agy, "agy has no cap and takes both parts in one run")

    def test_the_parts_partition_the_output(self):
        (self.proj / "decisions/working-mode.md").write_text("- **be terse**\n", encoding="utf-8")
        g, p, both = self.start("global"), self.start("project"), self.start()
        self.assertIn("LEARNED DISPOSITIONS", g)
        self.assertIn("cache-keepalive", g)
        self.assertNotIn("CWD project", g)
        self.assertIn("CWD project: demo", p)
        self.assertIn("- **be terse**", p)
        self.assertNotIn("LEARNED DISPOSITIONS", p)
        self.assertEqual(both, g + p)

    def test_a_project_that_fits_is_printed_whole(self):
        (self.proj / "decisions/working-mode.md").write_text("- **be terse**\n", encoding="utf-8")
        (self.proj / "intent.md").write_text("# I\n\n## What this is\n\nA compiler for X.\n", encoding="utf-8")
        p = self.start("project")
        self.assertIn("A compiler for X.", p)
        self.assertNotIn("did not fit", p)

    def test_an_oversized_project_part_stays_under_the_cap_and_names_what_to_read(self):
        self.big_project()
        p = self.start("project")
        self.assertLess(len(p), self.CAP)
        self.assertIn("- **rule 0**", p, "the lines that fit must still be printed")
        shown = p.count("\n- **rule ")
        self.assertIn(f"  {40 - shown} more line(s) did not fit", p, "every rule is either printed or counted")
        self.assertIn("did not fit in this hook's output. READ ~/obsidian_notes/projects/demo/decisions/working-mode.md IN FULL NOW", p)
        self.assertIn("`## What this is` did not fit", p)
        self.assertIn("Decided / Open", p, "the intent rule line must survive the degradation")

    def test_an_oversized_global_part_stays_under_the_cap_and_names_what_to_read(self):
        (self.vault / "agent/learned-dispositions.md").write_text(
            "".join(f"- **d{i}** " + "y" * 600 + "\n" for i in range(25)), encoding="utf-8")
        g = self.start("global")
        self.assertLess(len(g), self.CAP)
        self.assertIn("READ ~/obsidian_notes/agent/learned-dispositions.md IN FULL NOW", g)
        self.assertIn("cache-keepalive", g, "the lines after the dispositions must not be the part that is lost")

    def test_after_a_compaction_the_reads_come_first(self):
        (self.proj / "working-context.md").write_text("x\n", encoding="utf-8")
        (self.proj / "intent.md").write_text("# I\n\n## What this is\n\nA thing.\n", encoding="utf-8")
        (self.proj / "decisions/constraints.md").write_text("c\n", encoding="utf-8")
        for payload in ('{"source":"compact"}', '{"hook_event_name": "SessionStart", "source": "compact"}'):
            p = self.start("project", stdin=payload)
            self.assertTrue(p.startswith("CONTEXT WAS JUST COMPACTED"), p[:80])
            head = p.split("CWD project")[0]
            self.assertIn('vault_checkpoint(project="demo")', head)
            self.assertIn("projects/demo/intent.md, projects/demo/decisions/constraints.md", head)
            self.assertNotIn("procedure.md", head, "only files that exist are named")
            self.assertIn("If the user is not here", head)
            self.assertIn("do not rebuild and start nothing new", head,
                          "the owner's rule: the rebuild waits for them, or idle compaction can loop")
            self.assertIn("When the user's next message arrives, rebuild before anything else", head)
        self.assertNotIn("COMPACTED", self.start("project", stdin='{"source":"startup"}'))
        self.assertNotIn("COMPACTED", self.start("global", stdin='{"source":"compact"}'))

    # --- the reflection reminder: delivered on output the model already reads ---

    def test_claude_has_no_stop_hook_and_agy_keeps_its_only_channel(self):
        self.assertNotIn("Stop", json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"],
                         "a Stop hook that emits additionalContext costs an extra turn per fire")
        self.assertIn("Stop session-stop.sh", (AGY / "hooks.json").read_text(encoding="utf-8"))

    def test_one_reminder_text_feeds_every_channel(self):
        text = (REPO / "hooks/reflect-reminder.txt").read_text(encoding="utf-8")
        for needle in ("KNOWLEDGE CHECK", "DISPOSITION CHECK", "seen --match"):
            self.assertIn(needle, text)
        # The session log was written 47 times and read back never in a month of transcripts;
        # the owner dropped it on 2026-12-09. Nothing may ask an agent to write one again.
        self.assertNotIn("session log", text.lower())
        self.assertNotIn("session-log", text)
        for rel in ("hooks/session-stop.sh", "hooks/validate-vault-write.sh", "bin/checkpoint.py"):
            self.assertIn("reflect-reminder.txt", (REPO / rel).read_text(encoding="utf-8"), rel)

    def vault_write(self, claude):
        import subprocess
        note = self.proj / "good-note.md"
        note.write_text("---\ndate: 2026-12-09\ntags: [x]\ntype: concept\nstatus: active\n---\nsee [[other]]\n",
                        encoding="utf-8")
        payload = json.dumps({"session_id": "s1", "tool_input": {"file_path": str(note)}})
        return subprocess.run(["bash", str(REPO / "hooks/validate-vault-write.sh")], input=payload, text=True,
                              capture_output=True, env=self.env(claude), timeout=30).stdout

    def test_a_vault_write_delivers_the_reminder_once_an_hour_under_claude(self):
        first = json.loads(self.vault_write(claude=True))["hookSpecificOutput"]
        self.assertEqual(first["hookEventName"], "PostToolUse")
        self.assertIn("DISPOSITION CHECK", first["additionalContext"])
        self.assertEqual(self.vault_write(claude=True), "", "a second write inside the hour must be silent")
        markers = [f.name for f in (self.home / "cache/agent-configs/stop-reminders").iterdir()]
        self.assertFalse([m for m in markers if m.startswith("activity-")],
                         "no marker may be left for a Stop hook Claude Code no longer runs")

    def test_under_agy_the_write_only_leaves_the_marker_for_stop(self):
        self.assertEqual(self.vault_write(claude=False), "")
        markers = [f.name for f in (self.home / "cache/agent-configs/stop-reminders").iterdir()]
        self.assertTrue([m for m in markers if m.startswith("activity-")])

    def test_writing_a_checkpoint_prints_the_reminder(self):
        import subprocess, sys
        p = subprocess.run([sys.executable, str(REPO / "bin/checkpoint.py"), "write", "--project", "demo",
                            "--no-timeline"], input="### Current Goal\nx\n", text=True, capture_output=True,
                           env={**self.env(), "PATH": __import__("os").environ["PATH"]}, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("checkpoint written", p.stdout)
        self.assertIn("DISPOSITION CHECK", p.stdout)

    # --- graphify: the per-call reminder is removed after its installer writes it ---

    def test_graphify_call_reminders_are_dropped_and_other_hooks_kept(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("setup_graphify", REPO / "setup-graphify.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        proj = self.home / "repo"
        (proj / ".claude").mkdir(parents=True)
        nag = {"type": "command", "command": "[ -f graphify-out/graph.json ] && echo MANDATORY"}
        mine = {"type": "command", "command": "bash my-guard.sh"}
        (proj / ".claude/settings.json").write_text(json.dumps(
            {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [nag, mine]},
                                      {"matcher": "Read|Glob", "hooks": [nag]}]}}), encoding="utf-8")
        (proj / ".claude/settings.local.json").write_text(json.dumps(
            {"permissions": {}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [nag]}]}}), encoding="utf-8")
        mod.drop_call_reminders(proj)
        self.assertEqual(json.loads((proj / ".claude/settings.json").read_text())["hooks"]["PreToolUse"],
                         [{"matcher": "Bash", "hooks": [mine]}])
        self.assertEqual(json.loads((proj / ".claude/settings.local.json").read_text()), {"permissions": {}})
        self.assertIn("drop_call_reminders(project)", (REPO / "setup-graphify.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
