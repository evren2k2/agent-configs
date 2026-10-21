"""Independent contract tests for the intent-note change (delta mode, read budget,
migrate, repair, guard-intent hook, session-start INTENT block, agy adapter path).

Written from the stated contract and the public interfaces only, without reading the
author's tests. Every test runs against a throwaway vault / HOME.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CHECKPOINT = REPO / "bin" / "checkpoint.py"
GUARD = REPO / "hooks" / "guard-intent.sh"
SESSION_START = REPO / "hooks" / "session-start.sh"
ADAPTER = REPO / "hooks" / "agy-adapter.py"
SEP = "---CHECKPOINT---"
TODAY = date.today().isoformat()


def _load_checkpoint_module():
    spec = importlib.util.spec_from_file_location("checkpoint_under_test", CHECKPOINT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ledger(n: int, width: int = 200, start_date: str = "2026-01-01") -> str:
    lines = []
    for i in range(1, n + 1):
        pad = "x" * max(0, width - 40)
        lines.append(f"{i}. [{start_date}] item-{i:04d} {pad}")
    return "\n".join(lines)


class VaultCase(unittest.TestCase):
    """A temp vault with VAULT_PATH pointed at it; helpers drive the CLI."""

    project = "proj"

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.vault = Path(self._td.name) / "vault"
        self.pdir = self.vault / "projects" / self.project
        self.pdir.mkdir(parents=True)
        self.ctx = self.pdir / "working-context.md"
        self.intent = self.pdir / "intent.md"
        self.env = dict(os.environ, VAULT_PATH=str(self.vault),
                        XDG_CACHE_HOME=str(Path(self._td.name) / "cache"))

    def tearDown(self):
        self._td.cleanup()

    def cli(self, *args, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(CHECKPOINT), *args], input=stdin,
                              text=True, capture_output=True, env=self.env, timeout=60)

    def write(self, body: str, *extra) -> subprocess.CompletedProcess:
        p = self.cli("write", "--project", self.project, "--no-timeline", *extra, stdin=body)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def entries(self) -> list[str]:
        text = self.ctx.read_text(encoding="utf-8")
        parts = re.split(r"(?m)^---CHECKPOINT---[ \t]*$", text)
        return [e.strip() for e in parts[1:] if e.strip()]

    def seed(self, entries: list[str], preamble: str = "---\ndate: 2026-01-01\n---\n\n# ctx\n"):
        self.ctx.write_text(preamble + "".join(f"\n{SEP}\n{e}\n" for e in entries),
                            encoding="utf-8")

    @staticmethod
    def section(entry: str, heading: str) -> str:
        m = re.search(rf"(?im)^###\s+{re.escape(heading)}\b[^\n]*\n", entry)
        if not m:
            return ""
        rest = entry[m.end():]
        nxt = re.search(r"(?m)^###\s", rest)
        return (rest[:nxt.start()] if nxt else rest).strip()

    @staticmethod
    def items(section: str) -> list[str]:
        return [l[2:].strip() for l in section.splitlines() if l.startswith("- ")]


# =============================================================== A1 delta mode
class DeltaWriteContract(VaultCase):

    def enter_delta(self, text: str = "---\ndate: 2026-01-01\n---\n\n# intent\n\n## What this is\nA thing.\n"):
        self.intent.write_text(text, encoding="utf-8")

    def test_legacy_ledger_not_carried_in_delta_mode(self):
        """(a) a prior `### User Intent` ledger does not reach the new entry."""
        self.write("## Checkpoint — one\n\n### User Intent\n1. [2026-01-01] keep the API\n\n### Progress\np1\n")
        self.enter_delta()
        self.write("## Checkpoint — two\n\n### Progress\np2\n")
        newest = self.entries()[-1]
        self.assertNotIn("User Intent", newest)
        self.assertNotIn("keep the API", newest)

    def test_empty_delta_section_inserted_before_first_section(self):
        """(b) delta section exists, says `- (none pending)`, and precedes every other ###."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Current Goal\ng\n\n### Progress\np\n")
        newest = self.entries()[-1]
        headings = re.findall(r"(?m)^### .*$", newest)
        self.assertEqual(headings[0].strip(), "### Intent delta", headings)
        self.assertEqual(self.section(newest, "Intent delta"), "- (none pending)")

    def test_delta_section_placed_first_when_body_puts_it_last(self):
        """(b) a body that writes its delta section after other sections still ends with the
        delta section ahead of the first other `### ` section."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Current Goal\ng\n\n### Progress\np\n\n"
                   "### Intent delta\n- [2026-10-20] user wants X\n")
        newest = self.entries()[-1]
        headings = [h.strip() for h in re.findall(r"(?m)^### .*$", newest)]
        self.assertEqual(headings[0], "### Intent delta", headings)
        self.assertEqual(headings.count("### Intent delta"), 1, headings)

    def test_empty_delta_heading_as_last_line_not_duplicated(self):
        """(b) a body ending in a bare `### Intent delta` heading yields exactly one heading."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Current Goal\ng\n\n### Intent delta")
        newest = self.entries()[-1]
        self.assertEqual(len(re.findall(r"(?m)^### Intent delta", newest)), 1, newest)

    def test_ids_assigned_from_one(self):
        """(c) new items without ids get d1, d2 in order."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] alpha\n- [2026-10-20] beta\n\n### Progress\np\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d1 [2026-10-20] alpha", "d2 [2026-10-20] beta"])

    def test_ids_continue_past_ids_cited_in_intent_note(self):
        """(c) numbering continues from the highest id cited in intent.md."""
        self.enter_delta("# intent\n\n## Decided\n- The thing is blue. (d7)\n")
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] alpha\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d8 [2026-10-20] alpha"])

    def test_ids_continue_past_ids_in_kept_entries_even_when_migrated(self):
        """(c) an id used in an older kept entry is never reused, even after migration."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n- [2026-10-20] b\n- [2026-10-20] c\n")
        # user migrates d3 only; d1, d2 still pending
        self.intent.write_text(self.intent.read_text() + "\n## Decided\n- C is decided. (d3)\n")
        self.write("## Checkpoint — two\n\n### Intent delta\n- [2026-10-21] d-new\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d1 [2026-10-20] a", "d2 [2026-10-20] b", "d4 [2026-10-21] d-new"])

    def test_carry_forward_and_drop_migrated(self):
        """(d)+(e) pending prior items carried first; an item whose id intent.md cites is dropped."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n- [2026-10-20] b\n\n### Progress\np\n")
        self.intent.write_text(self.intent.read_text() + "\n## Decided\n- A holds. (d1)\n")
        self.write("## Checkpoint — two\n\n### Intent delta\n- [2026-10-21] c\n\n### Progress\np2\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d2 [2026-10-20] b", "d3 [2026-10-21] c"])

    def test_carry_when_body_has_no_delta_section(self):
        """(d) pending items are carried even when the new body omits the delta section."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n\n### Progress\np\n")
        self.write("## Checkpoint — two\n\n### Progress\np2\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d1 [2026-10-20] a"])

    def test_token_match_is_whole_token(self):
        """(d) intent.md citing d10 or d1x does not migrate d1."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n")
        self.intent.write_text(self.intent.read_text() + "\n- unrelated (d10), see d1x\n")
        self.write("## Checkpoint — two\n\n### Progress\np\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(len(its), 1, its)
        self.assertTrue(its[0].startswith("d1 "), its)

    def test_carry_from_most_recent_entry_with_section_skipping_legacy_entries(self):
        """(d) an entry without a delta section is skipped when finding the prior items."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n")
        # an entry appended by hand without any delta section
        self.ctx.write_text(self.ctx.read_text() + f"\n{SEP}\n## Checkpoint — hand\n\n### Progress\nq\n")
        self.write("## Checkpoint — three\n\n### Progress\np\n")
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d1 [2026-10-20] a"])

    def test_multiline_item_keeps_continuation(self):
        """Continuation lines stay with their item through a carry."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a — source: \"line one\n  line two\"\n")
        self.write("## Checkpoint — two\n\n### Progress\np\n")
        sec = self.section(self.entries()[-1], "Intent delta")
        self.assertIn("line two", sec)
        self.assertEqual(sec.count("line two"), 1)

    def test_same_body_twice_no_duplicates_without_ids(self):
        """(f) writing the identical body twice (items lacking ids) does not duplicate them."""
        self.enter_delta()
        body = "## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] alpha\n\n### Progress\np\n"
        self.write(body)
        self.write(body)
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        alphas = [i for i in its if "alpha" in i]
        self.assertEqual(len(alphas), 1, its)

    def test_same_body_twice_no_duplicates_with_ids(self):
        """(f) writing the identical body twice (items already carrying ids) is idempotent."""
        self.enter_delta()
        body = "## Checkpoint — one\n\n### Intent delta\n- d1 [2026-10-20] alpha\n\n### Progress\np\n"
        self.write(body)
        self.write(body)
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(its, ["d1 [2026-10-20] alpha"])

    def test_agent_copied_prior_items_plus_new_one_twice(self):
        """(f) the realistic shape: body repeats carried d1 plus a new undated-id item; a retry
        of the same write must not add the new item a second time."""
        self.enter_delta()
        self.write("## Checkpoint — one\n\n### Intent delta\n- [2026-10-20] a\n")
        body = "## Checkpoint — two\n\n### Intent delta\n- d1 [2026-10-20] a\n- [2026-10-21] b\n"
        self.write(body)
        self.write(body)
        its = self.items(self.section(self.entries()[-1], "Intent delta"))
        self.assertEqual(sum("] b" in i for i in its), 1, its)
        self.assertEqual(sum("] a" in i for i in its), 1, its)

    def test_legacy_mode_unchanged_ledger_carried(self):
        """Without intent.md the `### User Intent` ledger is carried forward."""
        self.write("## Checkpoint — one\n\n### User Intent\n1. [2026-01-01] keep the API\n\n### Progress\np\n")
        self.write("## Checkpoint — two\n\n### Progress\np2\n")
        newest = self.entries()[-1]
        self.assertIn("keep the API", self.section(newest, "User Intent"))
        self.assertNotIn("Intent delta", newest)

    def test_keep_five(self):
        """write keeps the last 5 entries in delta mode too."""
        self.enter_delta()
        for i in range(7):
            self.write(f"## Checkpoint — n{i}\n\n### Progress\np{i}\n")
        es = self.entries()
        self.assertEqual(len(es), 5)
        self.assertIn("n6", es[-1])
        self.assertIn("n2", es[0])


# =============================================================== A2 read budget
class ReadBudgetContract(VaultCase):

    def big_entry(self, n_items=500, width=200, header="## Checkpoint — big"):
        return (f"{header}\n\n### Current Goal\nGOAL-MARKER\n\n### User Intent\n"
                f"{_ledger(n_items, width)}\n\n### Progress\nPROGRESS-MARKER\n\n### Open\n- OPEN-MARKER\n")

    def read(self, *args) -> subprocess.CompletedProcess:
        return self.cli("read", "--project", self.project, *args)

    def note_line(self, out: str) -> str:
        lines = [l for l in out.splitlines() if f"checkpoint.py migrate --project {self.project}" in l]
        self.assertEqual(len(lines), 1, "expected exactly one cut note naming migrate")
        return lines[0]

    def test_cut_fits_budget_and_keeps_other_sections(self):
        """Output under ~budget, other sections intact, newest items kept as a contiguous suffix."""
        self.seed([self.big_entry()])
        p = self.read()
        self.assertEqual(p.returncode, 0, p.stderr)
        out = p.stdout
        self.assertLessEqual(len(out), 60_000 * 1.05, len(out))
        for mark in ("GOAL-MARKER", "PROGRESS-MARKER", "- OPEN-MARKER", "## Checkpoint — big"):
            self.assertIn(mark, out)
        shown = [int(n) for n in re.findall(r"(?m)^(\d+)\. \[", out)]
        self.assertTrue(shown, "no ledger items kept at all")
        self.assertEqual(shown[-1], 500, "newest item must be kept")
        self.assertEqual(shown, list(range(shown[0], 501)), "kept items must be the newest suffix")
        self.assertGreater(len(shown), 100, "the cut kept far fewer items than fit")

    def test_cut_note_states_counts_and_migrate(self):
        """The note states item count, char count, number shown, and names migrate --project p."""
        e = self.big_entry()
        self.seed([e])
        out = self.read().stdout
        note = self.note_line(out)
        ledger = _ledger(500, 200)
        shown = len(re.findall(r"(?m)^\d+\. \[", out))
        self.assertIn("500", note)
        self.assertTrue(f"{len(ledger):,}" in note or str(len(ledger)) in note, (len(ledger), note))
        self.assertRegex(note, rf"\b{shown}\b")

    def test_budget_zero_disables_cut(self):
        self.seed([self.big_entry()])
        out = self.read("--budget", "0").stdout
        self.assertEqual(len(re.findall(r"(?m)^\d+\. \[", out)), 500)
        self.assertNotIn("checkpoint.py migrate", out)

    def test_small_ledger_untouched(self):
        self.seed([self.big_entry(n_items=5)])
        out = self.read().stdout
        self.assertEqual(len(re.findall(r"(?m)^\d+\. \[", out)), 5)
        self.assertNotIn("checkpoint.py migrate", out)

    def test_ledger_flag_prints_full_newest_ledger_only(self):
        older = "## Checkpoint — old\n\n### User Intent\n1. [2026-01-01] OLDONLY\n"
        self.seed([older, self.big_entry()])
        out = self.read("--ledger").stdout
        self.assertEqual(out.strip(), _ledger(500, 200).strip())
        self.assertNotIn("PROGRESS-MARKER", out)
        self.assertNotIn("GOAL-MARKER", out)

    def test_render_read_function_custom_budget(self):
        """render_read(ctx, entries, n, budget=...) honours an explicit budget."""
        self.seed([self.big_entry()])
        os.environ["VAULT_PATH"] = str(self.vault)
        try:
            mod = _load_checkpoint_module()
            _, entries = mod.split_document(self.ctx.read_text())
            out = mod.render_read(self.ctx, entries, 1, budget=20_000)
        finally:
            os.environ.pop("VAULT_PATH", None)
        self.assertLessEqual(len(out), 20_000 * 1.05, len(out))
        self.assertIn("PROGRESS-MARKER", out)
        self.assertIn("500. [", out)

    def test_multi_entry_read_stays_under_budget(self):
        """-n 2 where both entries carry the (carried-forward) big ledger: whole output under
        ~budget. Only the newest ledger may be cut, so this probes whether the contract is
        satisfiable when older entries alone exceed it."""
        self.seed([self.big_entry(header="## Checkpoint — a"), self.big_entry(header="## Checkpoint — b")])
        out = self.read("-n", "2").stdout
        self.assertLessEqual(len(out), 60_000 * 1.05, len(out))

    def test_gap_banner_stays_under_budget(self):
        """Legacy mode: the newest entry dropped a huge ledger; the recovered-ledger banner
        must not push the whole output far over the budget."""
        self.seed([self.big_entry(header="## Checkpoint — a"),
                   "## Checkpoint — b\n\n### User Intent\n(see earlier)\n\n### Progress\np\n"])
        out = self.read().stdout
        self.assertIn("LEDGER GAP", out)
        self.assertLessEqual(len(out), 60_000 * 1.05, len(out))

    def test_delta_mode_read_points_at_intent_and_no_gap_banner(self):
        """Delta mode: pointer to intent.md leads the output; no LEDGER GAP banner even though
        an older entry has a ledger the newest lacks."""
        self.intent.write_text("# intent\n", encoding="utf-8")
        self.seed(["## Checkpoint — a\n\n### User Intent\n1. [2026-01-01] old intent\n",
                   "## Checkpoint — b\n\n### Intent delta\n- (none pending)\n\n### Progress\np\n"])
        out = self.read().stdout
        self.assertNotIn("LEDGER GAP", out)
        first_entry = out.index("## Checkpoint — b")
        self.assertIn(str(self.intent), out[:first_entry])
        lines = [l for l in out.splitlines() if l.strip()]
        # first line is the title "# <ctx> (k of n ...)"; the very next line is the pointer
        self.assertIn("intent.md", lines[0] + lines[1])

    def test_delta_mode_read_first_line_is_intent_pointer(self):
        """Strict reading of 'output must start with a pointer to intent.md'."""
        self.intent.write_text("# intent\n", encoding="utf-8")
        self.seed(["## Checkpoint — b\n\n### Intent delta\n- (none pending)\n"])
        out = self.read().stdout
        self.assertIn("intent.md", out.splitlines()[0])

    def test_legacy_gap_banner_still_present(self):
        """Control: legacy mode keeps the LEDGER GAP banner."""
        self.seed(["## Checkpoint — a\n\n### User Intent\n1. [2026-01-01] old intent\n",
                   "## Checkpoint — b\n\n### Progress\np\n"])
        out = self.read().stdout
        self.assertIn("LEDGER GAP", out)
        self.assertIn("old intent", out)


# =============================================================== A3 migrate
class MigrateContract(VaultCase):

    LEDGER = ("1. [2026-01-01] first item\n"
              "   continuation one\n"
              "      deeper continuation\n"
              "2. [2026-01-02] \"quoted\" second — with > and | chars\n"
              "3. third without a date\n")

    def draft_default(self) -> Path:
        return self.vault / "inbox" / f"{TODAY}-{self.project}-intent-draft.md"

    def test_draft_shape(self):
        self.seed(["## Checkpoint — old\n\n### User Intent\n1. [2025-01-01] STALE\n",
                   f"## Checkpoint — new\n\n### User Intent\n{self.LEDGER}\n### Progress\np\n"])
        p = self.cli("migrate", "--project", self.project)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.draft_default()
        self.assertTrue(out.exists(), list((self.vault / "inbox").glob("*")) if (self.vault / "inbox").exists() else "no inbox")
        text = out.read_text()
        self.assertTrue(text.startswith("---\n"))
        fm = text.split("---", 2)[1]
        for key in ("date:", "tags:", "type:", "status:"):
            self.assertIn(key, fm)
        blocks = re.findall(r"(?m)^### ledger .*$", text)
        self.assertEqual(blocks, ["### ledger 1 [2026-01-01]", "### ledger 2 [2026-01-02]", "### ledger 3"])
        b1 = text.split("### ledger 1 [2026-01-01]\n", 1)[1].split("### ledger 2", 1)[0]
        self.assertEqual(b1.splitlines()[:6], ["> first item", "> continuation one",
                                               "> deeper continuation", "- statement: ",
                                               "- tag: ", "- topic: "])
        self.assertIn('> "quoted" second — with > and | chars', text)
        self.assertIn("> third without a date", text)
        self.assertNotIn("STALE", text)
        self.assertFalse(self.intent.exists())

    def test_intro_line_before_first_item_is_not_a_block(self):
        """Only numbered items become `### ledger N` blocks."""
        self.seed([f"## Checkpoint — new\n\n### User Intent\n(carried forward; verbatim)\n{self.LEDGER}"])
        self.assertEqual(self.cli("migrate", "--project", self.project).returncode, 0)
        text = self.draft_default().read_text()
        blocks = re.findall(r"(?m)^### ledger (\S+)", text)
        self.assertEqual(blocks, ["1", "2", "3"], blocks)

    def test_out_path(self):
        self.seed([f"## Checkpoint — new\n\n### User Intent\n{self.LEDGER}"])
        dest = Path(self._td.name) / "elsewhere" / "draft.md"
        p = self.cli("migrate", "--project", self.project, "--out", str(dest))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(dest.exists())
        self.assertFalse(self.draft_default().exists())

    def test_no_working_context_exits_1(self):
        p = self.cli("migrate", "--project", "nonexistent")
        self.assertEqual(p.returncode, 1)
        self.assertFalse((self.vault / "inbox").exists() and any((self.vault / "inbox").iterdir()))

    def test_newest_without_ledger_exits_1(self):
        self.seed(["## Checkpoint — old\n\n### User Intent\n1. [2025-01-01] x\n",
                   "## Checkpoint — new\n\n### Progress\np\n"])
        p = self.cli("migrate", "--project", self.project)
        self.assertEqual(p.returncode, 1)
        self.assertFalse(self.draft_default().exists())

    def test_intent_exists_exits_1_and_force_drafts_without_touching_it(self):
        self.seed([f"## Checkpoint — new\n\n### User Intent\n{self.LEDGER}"])
        self.intent.write_text("ORIGINAL\n", encoding="utf-8")
        before = self.intent.stat().st_mtime_ns
        p = self.cli("migrate", "--project", self.project)
        self.assertEqual(p.returncode, 1)
        self.assertFalse(self.draft_default().exists())
        p = self.cli("migrate", "--project", self.project, "--force")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.draft_default().exists())
        self.assertEqual(self.intent.read_text(), "ORIGINAL\n")
        self.assertEqual(self.intent.stat().st_mtime_ns, before)


# =============================================================== A4 repair
class RepairContract(VaultCase):

    def test_repair_delta_mode_does_not_reinsert_ledger(self):
        self.intent.write_text("# intent\n", encoding="utf-8")
        self.seed(["## Checkpoint — a\n\n### User Intent\n1. [2026-01-01] old intent\n",
                   "## Checkpoint — b\n\n### Intent delta\n- (none pending)\n\n### Progress\np\n"])
        p = self.cli("repair", "--project", self.project, "--no-timeline")
        self.assertEqual(p.returncode, 0, p.stderr)
        newest = self.entries()[-1]
        self.assertNotIn("User Intent", newest)
        self.assertNotIn("old intent", newest)

    def test_repair_delta_mode_still_fixes_separator(self):
        self.intent.write_text("# intent\n", encoding="utf-8")
        self.seed(["## Checkpoint — a\n\n### User Intent\n1. [2026-01-01] old intent\n\n"
                   "## Checkpoint — b\n\n### Progress\np\n"])
        self.cli("repair", "--project", self.project, "--no-timeline")
        es = self.entries()
        self.assertEqual(len(es), 2)
        self.assertNotIn("old intent", es[-1])

    def test_repair_legacy_mode_reinserts_ledger(self):
        """Control: legacy mode repair splices the dropped ledger back."""
        self.seed(["## Checkpoint — a\n\n### User Intent\n1. [2026-01-01] old intent\n",
                   "## Checkpoint — b\n\n### Progress\np\n"])
        self.cli("repair", "--project", self.project, "--no-timeline")
        self.assertIn("old intent", self.entries()[-1])


# =============================================================== B guard-intent hook
class GuardIntentContract(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.pdir = self.root / "obsidian_notes" / "projects" / "demo"
        self.pdir.mkdir(parents=True)
        self.note = self.pdir / "intent.md"
        self.note.write_text("# intent\n\n## Decided\n- one (d1)\n\n", encoding="utf-8")

    def tearDown(self):
        self._td.cleanup()

    def hook(self, payload, raw: str | None = None) -> subprocess.CompletedProcess:
        data = raw if raw is not None else json.dumps(payload)
        return subprocess.run(["bash", str(GUARD)], input=data, text=True,
                              capture_output=True, timeout=30)

    def bash(self, cmd: str) -> int:
        return self.hook({"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode

    # ---- Write
    def test_write_new_file_allowed(self):
        p = self.pdir.parent / "fresh" / "intent.md"
        r = self.hook({"tool_name": "Write", "tool_input": {"file_path": str(p), "content": "x"}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_write_append_allowed_trailing_newlines_ignored(self):
        cur = self.note.read_text()
        r = self.hook({"tool_name": "Write", "tool_input": {
            "file_path": str(self.note), "content": cur.rstrip("\n") + "\n- two (d2)\n"}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_write_identical_allowed(self):
        r = self.hook({"tool_name": "Write", "tool_input": {
            "file_path": str(self.note), "content": self.note.read_text()}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_write_rewrite_refused_with_reason(self):
        r = self.hook({"tool_name": "Write", "tool_input": {
            "file_path": str(self.note), "content": "# intent\n\n## Decided\n- ONE CHANGED\n"}})
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.strip())

    def test_write_empty_refused(self):
        r = self.hook({"tool_name": "Write", "tool_input": {"file_path": str(self.note), "content": ""}})
        self.assertEqual(r.returncode, 2)

    def test_write_other_file_ignored(self):
        other = self.pdir / "notes.md"
        other.write_text("a\n")
        r = self.hook({"tool_name": "Write", "tool_input": {"file_path": str(other), "content": "b"}})
        self.assertEqual(r.returncode, 0)

    def test_write_similarly_named_file_ignored(self):
        """`intent.md.bak` is not `intent.md`."""
        other = self.pdir / "intent.md.bak"
        other.write_text("a\n")
        r = self.hook({"tool_name": "Write", "tool_input": {"file_path": str(other), "content": "b"}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_write_intent_outside_vault_ignored(self):
        other = self.root / "elsewhere" / "intent.md"
        other.parent.mkdir()
        other.write_text("a\n")
        r = self.hook({"tool_name": "Write", "tool_input": {"file_path": str(other), "content": "b"}})
        self.assertEqual(r.returncode, 0)

    # ---- Edit
    def test_edit_append_allowed(self):
        r = self.hook({"tool_name": "Edit", "tool_input": {
            "file_path": str(self.note), "old_string": "- one (d1)", "new_string": "- one (d1)\n- two (d2)"}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_edit_change_refused(self):
        r = self.hook({"tool_name": "Edit", "tool_input": {
            "file_path": str(self.note), "old_string": "- one (d1)", "new_string": "- uno (d1)"}})
        self.assertEqual(r.returncode, 2)

    def test_edit_delete_refused(self):
        r = self.hook({"tool_name": "Edit", "tool_input": {
            "file_path": str(self.note), "old_string": "- one (d1)\n", "new_string": ""}})
        self.assertEqual(r.returncode, 2)

    def test_edit_replace_all_refused_even_if_append(self):
        r = self.hook({"tool_name": "Edit", "tool_input": {
            "file_path": str(self.note), "old_string": "- one", "new_string": "- one more",
            "replace_all": True}})
        self.assertEqual(r.returncode, 2)

    def test_edit_other_file_ignored(self):
        r = self.hook({"tool_name": "Edit", "tool_input": {
            "file_path": str(self.pdir / "working-context.md"), "old_string": "a", "new_string": "b"}})
        self.assertEqual(r.returncode, 0)

    # ---- Bash refusals
    def test_bash_sed_i_refused(self):
        self.assertEqual(self.bash(f"sed -i 's/one/uno/' {self.note}"), 2)

    def test_bash_perl_i_refused(self):
        self.assertEqual(self.bash(f"perl -i -pe 's/one/uno/' {self.note}"), 2)

    def test_bash_redirect_truncate_refused(self):
        self.assertEqual(self.bash(f"echo hi > {self.note}"), 2)

    def test_bash_redirect_tilde_path_refused(self):
        self.assertEqual(self.bash("printf x > ~/obsidian_notes/projects/demo/intent.md"), 2)

    def test_bash_tee_refused(self):
        self.assertEqual(self.bash(f"echo hi | tee {self.note}"), 2)

    def test_bash_rm_refused(self):
        self.assertEqual(self.bash(f"rm -f {self.note}"), 2)

    def test_bash_mv_away_refused(self):
        self.assertEqual(self.bash(f"mv {self.note} /tmp/x.md"), 2)

    def test_bash_mv_onto_refused(self):
        self.assertEqual(self.bash(f"mv /tmp/x.md {self.note}"), 2)

    # ---- Bash allowances
    def test_bash_cat_append_allowed(self):
        self.assertEqual(self.bash(f"cat >> {self.note} <<'EOF'\n- two (d2)\nEOF"), 0)

    def test_bash_tee_a_allowed(self):
        self.assertEqual(self.bash(f"echo '- two' | tee -a {self.note}"), 0)

    def test_bash_read_and_grep_allowed(self):
        self.assertEqual(self.bash(f"cat {self.note}"), 0)
        self.assertEqual(self.bash(f"grep -n Decided {self.note} | head"), 0)
        self.assertEqual(self.bash(f"wc -l {self.note} && sed -n '1,5p' {self.note}"), 0)

    def test_bash_heredoc_prose_mention_allowed(self):
        cmd = ("cat > README.md <<'EOF'\n# Notes\nThe user's intent lives in projects/<p>/intent.md;\n"
               "agents may only append to it.\nEOF")
        self.assertEqual(self.bash(cmd), 0)

    def test_bash_prose_mention_with_word_truncate_allowed(self):
        """Prose that uses the word 'truncate' next to the path is still just prose."""
        cmd = ("cat > README.md <<'EOF'\nAgents never truncate projects/<p>/intent.md; they append.\nEOF")
        self.assertEqual(self.bash(cmd), 0)

    def test_bash_unrelated_mv_then_prose_mention_allowed(self):
        """A mv of another file earlier in the command must not taint a later prose mention."""
        cmd = ("mv /tmp/a.txt /tmp/b.txt && cat > README.md <<'EOF'\n"
               "See projects/<p>/intent.md for the user's intent.\nEOF")
        self.assertEqual(self.bash(cmd), 0)

    def test_bash_sed_i_other_file_then_grep_intent_allowed(self):
        cmd = f"sed -i 's/a/b/' /tmp/other.txt && grep -c Decided {self.note}"
        self.assertEqual(self.bash(cmd), 0)

    def test_bash_tee_long_append_allowed(self):
        """`tee --append` is `tee -a`."""
        self.assertEqual(self.bash(f"echo x | tee --append {self.note}"), 0)

    def test_bash_cp_onto_refused(self):
        """cp over the note rewrites it (not in the contract's example list)."""
        self.assertEqual(self.bash(f"cp /tmp/x.md {self.note}"), 2)

    def test_bash_rm_unrelated_intent_md_allowed(self):
        """Only obsidian_notes/projects/<p>/intent.md is guarded."""
        self.assertEqual(self.bash("rm -f /tmp/scratch/intent.md"), 0)

    def test_bash_unrelated_command_allowed(self):
        self.assertEqual(self.bash("rm -rf /tmp/build && ls"), 0)

    # ---- robustness
    def test_malformed_json_allows(self):
        self.assertEqual(self.hook(None, raw="{not json").returncode, 0)

    def test_empty_stdin_allows(self):
        self.assertEqual(self.hook(None, raw="").returncode, 0)

    def test_null_tool_input_allows(self):
        self.assertEqual(self.hook({"tool_name": "Edit", "tool_input": None}).returncode, 0)

    def test_other_tool_ignored(self):
        self.assertEqual(self.hook({"tool_name": "Read", "tool_input": {"file_path": str(self.note)}}).returncode, 0)


# =============================================================== C/D session start + agy
WHAT_LINES = [f"what-line-{i:02d}" for i in range(1, 15)]   # 14 non-blank lines


def _make_home(root: Path, project: str, with_intent: bool = True) -> Path:
    home = root / "home"
    pdir = home / "obsidian_notes" / "projects" / project
    pdir.mkdir(parents=True)
    (home / ".agent-configs").symlink_to(REPO)
    if with_intent:
        body = ["---", "date: 2026-10-20", "tags: [intent]", "type: decision", "status: active",
                "---", "", "# Intent", "", "## What this is", ""]
        for i, l in enumerate(WHAT_LINES):
            body.append(l)
            if i % 3 == 0:
                body.append("   ")                     # blank-ish lines must be skipped
        body += ["", "### sub-heading inside what", "", "## Decided", "- DECIDED-SECRET (d1)",
                 "", "## Open", "- OPEN-SECRET"]
        (pdir / "intent.md").write_text("\n".join(body) + "\n", encoding="utf-8")
    return home


def _session_env(home: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "XDG_CACHE_HOME", "VAULT_PATH")}
    env["HOME"] = str(home)
    return env


class SessionStartIntentContract(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.cwd = self.root / "work" / "My_Proj"     # maps to my-proj
        self.cwd.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def run_hook(self, home: Path) -> str:
        p = subprocess.run(["bash", str(SESSION_START)], input="{}", text=True, capture_output=True,
                           cwd=self.cwd, env=_session_env(home), timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def check_intent_block(self, out: str):
        lines = out.splitlines()
        idx = [i for i, l in enumerate(lines) if l.startswith("INTENT —")]
        self.assertEqual(len(idx), 1, out)
        following = lines[idx[0] + 1: idx[0] + 1 + 12]
        expected = WHAT_LINES[:12]
        self.assertEqual([l.strip() for l in following], expected, out)
        self.assertNotIn(WHAT_LINES[12], out)
        self.assertNotIn("DECIDED-SECRET", out)
        self.assertNotIn("OPEN-SECRET", out)

    def test_intent_block_printed(self):
        out = self.run_hook(_make_home(self.root, "my-proj"))
        self.assertIn("CWD project: my-proj", out)
        self.check_intent_block(out)

    def test_no_intent_block_without_note(self):
        out = self.run_hook(_make_home(self.root, "my-proj", with_intent=False))
        self.assertIn("CWD project: my-proj", out)
        self.assertNotIn("INTENT —", out)

    def test_what_this_is_short_section(self):
        """Fewer than 12 lines: all printed, nothing from the next section."""
        home = _make_home(self.root, "my-proj", with_intent=False)
        (home / "obsidian_notes/projects/my-proj/intent.md").write_text(
            "# I\n\n## What this is\n\nA compiler for X.\nUsers: Y.\n\n## Decided\n- DECIDED-SECRET\n")
        out = self.run_hook(home)
        lines = out.splitlines()
        i = next(k for k, l in enumerate(lines) if l.startswith("INTENT —"))
        self.assertEqual(lines[i + 1:i + 3], ["A compiler for X.", "Users: Y."])
        self.assertNotIn("DECIDED-SECRET", out)


class AgyAdapterIntentContract(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.cwd = self.root / "work" / "My_Proj"
        self.cwd.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def test_preinvocation_injects_intent_block(self):
        home = _make_home(self.root, "my-proj")
        payload = {"conversationId": str(uuid.uuid4()), "workspacePaths": [str(self.cwd)],
                   "transcriptPath": ""}
        p = subprocess.run([sys.executable, str(ADAPTER), "PreInvocation", "session-start.sh"],
                           input=json.dumps(payload), text=True, capture_output=True,
                           cwd=self.root, env=_session_env(home), timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        msg = out["injectSteps"][0]["ephemeralMessage"]
        self.assertIn("\nINTENT —", "\n" + msg)
        self.assertIn(WHAT_LINES[0], msg)
        self.assertNotIn("DECIDED-SECRET", msg)
        self.assertTrue(msg.startswith("Vault: ~/obsidian_notes/"), msg[:200])

    def test_repo_vault_rules_mention_intent(self):
        text = (REPO / ".antigravity/plugins/obsidian/skills/obsidian-vault-rules/SKILL.md").read_text()
        self.assertIn("intent.md", text)

    def test_repo_agy_checkpoint_skill_has_delta_heading(self):
        text = (REPO / ".antigravity/plugins/obsidian/skills/checkpoint/SKILL.md").read_text()
        self.assertIn("### Intent delta", text)

    def test_installed_agy_checkpoint_skill_is_current(self):
        """agy runs the COPY under ~/.gemini/config/plugins (bin/agentcfg AGY_ACTIVE)."""
        installed = Path.home() / ".gemini/config/plugins/obsidian/skills/checkpoint/SKILL.md"
        if not installed.parent.parent.parent.exists():
            self.skipTest(f"agy plugin root not installed on this machine: {installed}")
        self.assertIn("### Intent delta", installed.read_text())

    def test_installed_agy_vault_rules_mention_intent(self):
        installed = Path.home() / ".gemini/config/plugins/obsidian/skills/obsidian-vault-rules/SKILL.md"
        if not installed.parent.parent.parent.exists():
            self.skipTest(f"agy plugin root not installed on this machine: {installed}")
        self.assertIn("intent.md", installed.read_text())


if __name__ == "__main__":
    unittest.main()
