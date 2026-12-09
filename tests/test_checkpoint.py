"""Unit tests for bin/checkpoint.py — the single ---CHECKPOINT--- implementation.

Run from repo root:
    py -3 -m unittest tests.test_checkpoint -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import checkpoint as cp  # noqa: E402


PREAMBLE = textwrap.dedent("""\
    ---
    date: 2026-01-01
    tags: [demo]
    type: mission
    status: active
    project: demo
    ---

    # demo — Working Context

    ## Mission
    Hand-maintained prose that must survive every trim. Links to [[something]].
    """)


def entry(tag: str, goal: str = "a goal") -> str:
    return textwrap.dedent(f"""\
        ## Checkpoint — 2026-02-01 10:00 ({tag})

        ### Current Goal
        {goal}

        ### Progress
        - [x] did the thing

        ### Open / Blocked
        - [ ] one thing left
        """).strip()


class VaultTempCase(unittest.TestCase):
    """Each test gets a throwaway vault via VAULT_PATH (same env var vault.py reads)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name)
        self._prev = os.environ.get("VAULT_PATH")
        os.environ["VAULT_PATH"] = str(self.vault)
        (self.vault / "projects" / "demo").mkdir(parents=True)
        self.ctx = self.vault / "projects" / "demo" / "working-context.md"

    def tearDown(self):
        if self._prev is None:
            os.environ.pop("VAULT_PATH", None)
        else:
            os.environ["VAULT_PATH"] = self._prev
        self.tmp.cleanup()

    def write(self, body: str, keep: int = 5, timeline: bool = False):
        class A:
            project, no_timeline = "demo", not timeline
        A.keep = keep
        from io import StringIO
        prev, sys.stdin = sys.stdin, StringIO(body)
        out, sys.stdout = sys.stdout, StringIO()
        try:
            return cp.cmd_write(A)
        finally:
            sys.stdin, sys.stdout = prev, out


class SplitJoinTests(unittest.TestCase):
    def test_no_separator_is_all_preamble(self):
        pre, entries = cp.split_document(PREAMBLE)
        self.assertEqual(pre, PREAMBLE)
        self.assertEqual(entries, [])

    def test_splits_and_drops_empties(self):
        text = PREAMBLE + f"\n{cp.SEP}\n{entry('a')}\n{cp.SEP}\n\n{cp.SEP}\n{entry('b')}\n"
        pre, entries = cp.split_document(text)
        self.assertIn("Hand-maintained prose", pre)
        self.assertEqual(len(entries), 2)
        self.assertIn("(a)", entries[0])
        self.assertIn("(b)", entries[1])

    def test_round_trip_is_stable(self):
        text = cp.join_document(PREAMBLE, [entry("a"), entry("b")])
        pre, entries = cp.split_document(text)
        self.assertEqual(cp.join_document(pre, entries), text)

    def test_join_without_preamble_has_no_leading_blank(self):
        out = cp.join_document("", [entry("a")])
        self.assertTrue(out.startswith(cp.SEP))

    def test_inline_marker_mention_is_not_a_separator(self):
        """Real notes document the format in prose; that must not split the file.
        projects/kahin-v1-internal/working-context.md does exactly this."""
        preamble = (
            "# demo — Working Context\n\n"
            "> Checkpoints are `" + cp.SEP + "`-delimited and appended newest LAST.\n\n"
            "Another paragraph mentioning " + cp.SEP + " mid-sentence.\n"
        )
        text = preamble + f"\n{cp.SEP}\n{entry('only')}\n"
        pre, entries = cp.split_document(text)
        self.assertEqual(len(entries), 1)
        self.assertIn("(only)", entries[0])
        self.assertIn("newest LAST", pre)
        self.assertIn("mid-sentence", pre)

    def test_trailing_whitespace_on_separator_still_splits(self):
        text = f"pre\n{cp.SEP}  \n{entry('a')}\n"
        _, entries = cp.split_document(text)
        self.assertEqual(len(entries), 1)

    def test_entry_header_strips_marker(self):
        self.assertEqual(cp.entry_header(entry("tagged")), "2026-02-01 10:00 (tagged)")
        self.assertEqual(cp.entry_header("no header here"), "(no header)")


class PathTests(VaultTempCase):
    def test_project_and_agent_paths(self):
        self.assertEqual(cp.context_path(self.vault, "demo"), self.ctx)
        self.assertEqual(cp.context_path(self.vault, None),
                         self.vault / "agent" / "working-context.md")

    def test_project_of(self):
        self.assertEqual(cp.project_of(self.ctx), "demo")
        self.assertIsNone(cp.project_of(self.vault / "agent" / "working-context.md"))

    def test_old_single_file_timeline_beside_project_else_root(self):
        self.assertEqual(cp.timeline_path(self.ctx), self.ctx.parent / "timeline.md")
        agent_ctx = self.vault / "agent" / "working-context.md"
        self.assertEqual(cp.timeline_path(agent_ctx), self.vault / "timeline.md")

    def test_a_new_timeline_file_is_named_by_its_first_day_beside_the_context(self):
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"),
                         self.ctx.parent / "timeline" / "2026-12-09.md")
        agent_ctx = self.vault / "agent" / "working-context.md"
        self.assertEqual(cp.timeline_segment(agent_ctx, "2026-12-09"),
                         self.vault / "agent" / "timeline" / "2026-12-09.md")

    def test_the_timeline_is_split_by_size_not_by_the_calendar(self):
        """A file takes digests until it reaches TIMELINE_SEGMENT, whatever the dates; then
        the next digest starts a new file, a second one on the same day if need be."""
        d = self.ctx.parent / "timeline"
        d.mkdir()
        (d / "2026-01-05.md").write_text("x" * (cp.TIMELINE_SEGMENT + 1))
        (d / "2026-03-02.md").write_text("small")
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"), d / "2026-03-02.md")   # months later, same file
        (d / "2026-03-02.md").write_text("x" * cp.TIMELINE_SEGMENT)
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"), d / "2026-12-09.md")
        (d / "2026-12-09.md").write_text("x" * cp.TIMELINE_SEGMENT)
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"), d / "2026-12-09-2.md")
        (d / "2026-12-09-2.md").write_text("small")
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"), d / "2026-12-09-2.md")
        for k in range(3, 12):                                    # -10 sorts after -9, not after -1
            (d / f"2026-12-09-{k}.md").write_text("x" * cp.TIMELINE_SEGMENT if k < 11 else "small")
        (d / "2026-12-09-2.md").write_text("x" * cp.TIMELINE_SEGMENT)
        self.assertEqual(cp.timeline_segment(self.ctx, "2026-12-09"), d / "2026-12-09-11.md")


class WriteTests(VaultTempCase):
    def test_creates_file_with_frontmatter_when_absent(self):
        self.write(entry("first"))
        text = self.ctx.read_text()
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("project: demo", text)
        self.assertIn("(first)", text)

    def test_preamble_survives_trimming(self):
        self.ctx.write_text(PREAMBLE + f"\n{cp.SEP}\n{entry('oldest')}\n")
        for i in range(6):
            self.write(entry(f"n{i}"))
        text = self.ctx.read_text()
        self.assertIn("Hand-maintained prose that must survive every trim", text)
        self.assertIn("[[something]]", text)
        self.assertIn("project: demo", text)

    def test_preamble_that_mentions_the_marker_survives_write_and_trim(self):
        """The regression that made SEP_RE line-anchored: a prose mention of the
        marker in the preamble used to be read as a separator, so the text after it
        became an 'entry' and got trimmed away on the sixth write."""
        preamble = (
            "---\ndate: 2026-01-01\ntype: mission\nstatus: active\nproject: demo\n---\n\n"
            "# demo — Working Context\n\n"
            "> **Ordering convention.** Checkpoints are `" + cp.SEP + "`-delimited "
            "and appended newest LAST. Do not invert.\n"
        )
        self.ctx.write_text(preamble)
        for i in range(6):
            self.write(entry(f"n{i}"), keep=5)
        text = self.ctx.read_text()
        self.assertIn("Ordering convention", text)
        self.assertIn("Do not invert", text)
        _, entries = cp.split_document(text)
        self.assertEqual(len(entries), 5)

    def test_keeps_only_last_n(self):
        for i in range(8):
            self.write(entry(f"n{i}"), keep=5)
        _, entries = cp.split_document(self.ctx.read_text())
        self.assertEqual(len(entries), 5)
        self.assertIn("(n3)", entries[0])
        self.assertIn("(n7)", entries[-1])

    def test_oldest_is_the_one_dropped(self):
        self.write(entry("keeper"), keep=2)
        self.write(entry("middle"), keep=2)
        self.write(entry("newest"), keep=2)
        text = self.ctx.read_text()
        self.assertNotIn("(keeper)", text)
        self.assertIn("(middle)", text)
        self.assertIn("(newest)", text)

    def test_empty_body_is_refused(self):
        self.assertEqual(self.write("   \n  "), 2)
        self.assertFalse(self.ctx.exists())

    def test_headerless_body_gets_a_header(self):
        self.write("### Current Goal\njust a body, no header line")
        _, entries = cp.split_document(self.ctx.read_text())
        self.assertTrue(entries[0].startswith("## Checkpoint — "))


class TimelineTests(VaultTempCase):
    def segment(self) -> Path:
        from datetime import date
        return cp.timeline_segment(self.ctx, date.today().isoformat())

    def test_write_appends_to_timeline(self):
        self.write(entry("tracked"), timeline=True)
        tl = self.segment()
        self.assertTrue(tl.exists())
        text = tl.read_text()
        self.assertIn("tags: [agent_util, timeline]", text)
        self.assertIn("project: demo", text)
        self.assertIn("(tracked)", text)

    def test_timeline_keeps_entries_that_working_context_trimmed(self):
        for i in range(7):
            self.write(entry(f"n{i}"), keep=2, timeline=True)
        ctx_text = self.ctx.read_text()
        tl_text = self.segment().read_text()
        self.assertNotIn("(n0)", ctx_text)      # trimmed out of the circular buffer
        self.assertIn("(n0)", tl_text)          # but preserved permanently
        self.assertIn("(n6)", tl_text)

    def test_cmd_timeline_is_a_noop_without_checkpoints(self):
        self.ctx.write_text(PREAMBLE)

        class A:
            file = str(self.ctx)
        self.assertEqual(cp.cmd_timeline(A), 0)
        self.assertFalse((self.ctx.parent / "timeline.md").exists())
        self.assertFalse((self.ctx.parent / "timeline").exists())

    def test_an_existing_single_file_timeline_is_left_as_it_is(self):
        """New digests go to the month's file; the file from before the split is not
        appended to, rewritten or moved (the owner: help future files, do not go back
        and modify past ones)."""
        old = self.ctx.parent / "timeline.md"
        old.write_text("# Project Timeline\n\n## 2026-01-01\n- 2026-01-01 09:00\n  old digest\n")
        before = old.read_text()
        self.write(entry("after-the-split"), timeline=True)
        self.assertEqual(old.read_text(), before)
        seg = self.segment().read_text()
        self.assertIn("(after-the-split)", seg)
        self.assertNotIn("old digest", seg)
        self.assertIn("../timeline.md", seg)             # the segment says where earlier months are

    def test_repair_does_not_repeat_a_digest_the_old_file_already_holds(self):
        self.write(entry("known"), timeline=False)
        header = cp.entry_header(cp.split_document(self.ctx.read_text())[1][-1])
        (self.ctx.parent / "timeline.md").write_text(f"# Project Timeline\n- x\n  {header}\n")

        class A:
            project, keep, no_timeline = "demo", 5, False
        from io import StringIO
        out, sys.stdout = sys.stdout, StringIO()
        try:
            cp.cmd_repair(A)
        finally:
            sys.stdout = out
        self.assertFalse(self.segment().exists())

    def test_cmd_timeline_is_a_noop_for_a_missing_file(self):
        class A:
            file = str(self.vault / "nope" / "working-context.md")
        self.assertEqual(cp.cmd_timeline(A), 0)


class TimelineDigestTests(unittest.TestCase):
    def test_line1_is_header_plus_goal(self):
        line1, _ = cp.timeline_lines(entry("tag", goal="ship the thing"))
        self.assertIn("Checkpoint — 2026-02-01 10:00 (tag)", line1)
        self.assertIn("ship the thing", line1)

    def test_line2_carries_progress_and_open_items(self):
        _, line2 = cp.timeline_lines(entry("tag"))
        self.assertIn("did the thing", line2)
        self.assertIn("left: one thing left", line2)

    def test_no_sections_yields_placeholder(self):
        _, line2 = cp.timeline_lines("## Checkpoint — 2026-01-01 00:00\n\nprose only")
        self.assertEqual(line2, "(no notable details)")

    def test_bugs_and_decisions_are_surfaced(self):
        e = textwrap.dedent("""\
            ## Checkpoint — 2026-01-01 00:00

            ### Bugs
            - **off-by-one in the trim** details follow

            ### Key Decisions
            - **keep 5, not 10** rationale follows
            """)
        _, line2 = cp.timeline_lines(e)
        self.assertIn("BUG: off-by-one in the trim", line2)
        self.assertIn("DECISION: keep 5, not 10", line2)


class IntentCarryTests(unittest.TestCase):
    """The ledger must survive the 5-entry buffer; that is its whole purpose."""

    def test_absent_ledger_is_inserted_before_the_first_section(self):
        prior = ('## Checkpoint — 2026-01-01 00:00\n\n'
                 '### User Intent\n1. "make it fast"\n\n### Current Goal\nspeed\n')
        body = '## Checkpoint — 2026-01-02 00:00\n\n### Current Goal\nstill speed\n'
        out = cp.carry_intent(body, [prior])
        self.assertIn('### User Intent', out)
        self.assertIn('1. "make it fast"', out)
        self.assertLess(out.index("### User Intent"), out.index("### Current Goal"))

    def test_new_items_are_appended_below_the_carried_ones(self):
        prior = '## C\n\n### User Intent\n1. "make it fast"\n\n### Current Goal\nx\n'
        body = '## C\n\n### User Intent\n2. "and correct"\n\n### Current Goal\ny\n'
        out = cp.carry_intent(body, [prior])
        self.assertLess(out.index('"make it fast"'), out.index('"and correct"'))

    def test_carry_is_idempotent(self):
        prior = '## C\n\n### User Intent\n1. "a"\n\n### Current Goal\nx\n'
        once = cp.carry_intent('## C\n\n### Current Goal\ny\n', [prior])
        twice = cp.carry_intent(once, [prior])
        self.assertEqual(once.count('1. "a"'), twice.count('1. "a"'))

    def test_ledger_reaches_back_past_entries_that_lack_one(self):
        old = '## C\n\n### User Intent\n1. "a"\n\n### Current Goal\nx\n'
        mid = '## C\n\n### Current Goal\nno ledger here\n'
        out = cp.carry_intent('## C\n\n### Current Goal\nz\n', [old, mid])
        self.assertIn('1. "a"', out)

    def test_no_prior_ledger_leaves_the_body_untouched(self):
        body = '## C\n\n### Current Goal\nx\n'
        self.assertEqual(cp.carry_intent(body, ['## C\n\n### Progress\nnone\n']), body)

    def test_ledger_survives_trimming_past_the_buffer(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name)
        (vault / "projects" / "demo").mkdir(parents=True)
        prev_root = cp.vault_root
        cp.vault_root = lambda: vault
        self.addCleanup(setattr, cp, "vault_root", prev_root)   # leaked into later tests

        def write(body, keep=2):
            class A:
                project, no_timeline, no_carry = "demo", True, False
            A.keep = keep
            from io import StringIO
            prev, sys.stdin = sys.stdin, StringIO(body)
            out, sys.stdout = sys.stdout, StringIO()
            try:
                cp.cmd_write(A)
            finally:
                sys.stdin, sys.stdout = prev, out

        write('### User Intent\n1. "the original ask"\n\n### Current Goal\nstart\n')
        write('### Current Goal\nmiddle\n')
        write('### Current Goal\nend\n')

        text = (vault / "projects" / "demo" / "working-context.md").read_text()
        _, entries = cp.split_document(text)
        self.assertEqual(len(entries), 2)              # first entry was trimmed away
        self.assertIn('1. "the original ask"', entries[-1])   # intent still present


class LedgerGapTests(unittest.TestCase):
    """The 2026-09-20/21 failure: three checkpoints appended by hand (no
    `checkpoint.py write`), each replacing the ledger with "items 1–48 are in the
    earlier checkpoint". The next session read n=1 and lost every binding item."""

    MORNING = ('## Checkpoint — 2026-09-20 (morning)\n\n### User Intent\n'
               '1. "opus subagents write their own verification, no santa"\n'
               '2. "you are the manager"\n\n### Current Goal\nship\n')
    NOON = ('## Checkpoint — 2026-09-20 12:30\n\n'
            '### User Intent (ledger continues from item 2 of the morning checkpoint)\n'
            '3. "the outline is not the hard truth; I am"\n\n### Current Goal\nstill ship\n')
    NIGHT = ('## Checkpoint — 2026-09-21 04:45\n\n'
             '### User Intent — verbatim ledger (items 1–3 in earlier checkpoints)\n'
             '4. "update the checkpoint"\n\n### Current Goal\nnew session\n')

    def test_intact_chain_has_no_gap(self):
        carried = cp.carry_intent(self.NOON, [self.MORNING])
        self.assertEqual(cp.ledger_gap([self.MORNING, carried]), "")

    def test_pointer_ledger_is_a_gap(self):
        gap = cp.ledger_gap([self.MORNING, self.NOON])
        self.assertIn('"you are the manager"', gap)
        self.assertNotIn("hard truth", gap)          # the newest entry's own items stay put

    def test_gap_walks_the_whole_chain_oldest_first(self):
        gap = cp.ledger_gap([self.MORNING, self.NOON, self.NIGHT])
        self.assertLess(gap.index("manager"), gap.index("hard truth"))
        self.assertNotIn("update the checkpoint", gap)

    def test_render_read_appends_the_dropped_ledger_on_n_1(self):
        out = cp.render_read(Path("x"), [self.MORNING, self.NOON, self.NIGHT], 1)
        self.assertIn("LEDGER GAP", out)
        self.assertIn("no santa", out)
        self.assertLess(out.index("update the checkpoint"), out.index("LEDGER GAP"))

    def test_render_read_is_quiet_when_the_ledger_was_carried(self):
        carried = cp.carry_intent(self.NOON, [self.MORNING])
        out = cp.render_read(Path("x"), [self.MORNING, carried], 1)
        self.assertNotIn("LEDGER GAP", out)


class RepairTests(unittest.TestCase):
    """`repair` must turn a hand-appended file into what `write` would have produced."""

    def _hand_appended(self):
        # what `cat >> working-context.md <<EOF` leaves behind: a header with a bare
        # markdown rule above it and no ---CHECKPOINT--- separator
        return (PREAMBLE + f"\n{cp.SEP}\n" + LedgerGapTests.MORNING +
                "\n\n---\n\n" + LedgerGapTests.NOON + "\n\n" + LedgerGapTests.NIGHT)

    def test_headers_without_separators_become_records(self):
        fixed, notes = cp.repair_document(self._hand_appended())
        _, entries = cp.split_document(fixed)
        self.assertEqual(len(entries), 3)
        self.assertEqual(sum("separator inserted" in n for n in notes), 2)
        self.assertNotIn("\n---\n\n---CHECKPOINT---", fixed)    # stray HR removed

    def test_repair_splices_the_dropped_ledger_into_the_newest_entry(self):
        fixed, notes = cp.repair_document(self._hand_appended())
        _, entries = cp.split_document(fixed)
        self.assertIn('"you are the manager"', entries[-1])
        self.assertIn("hard truth", entries[-1])
        self.assertLess(entries[-1].index("manager"), entries[-1].index("update the checkpoint"))
        self.assertEqual(cp.ledger_gap(entries), "")

    def test_repair_is_idempotent_and_silent_on_a_sound_file(self):
        fixed, _ = cp.repair_document(self._hand_appended())
        again, notes = cp.repair_document(fixed)
        self.assertEqual(again, fixed)
        self.assertEqual(notes, [])

    def test_repair_leaves_the_preamble_alone(self):
        fixed, _ = cp.repair_document(self._hand_appended())
        self.assertTrue(fixed.startswith(PREAMBLE.rstrip()))

    def test_cmd_repair_writes_timeline_and_trims(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name); (vault / "projects" / "demo").mkdir(parents=True)
        prev = cp.vault_root; cp.vault_root = lambda: vault
        self.addCleanup(setattr, cp, "vault_root", prev)
        ctx = vault / "projects" / "demo" / "working-context.md"
        ctx.write_text(self._hand_appended(), encoding="utf-8")

        class A:
            project, keep, no_timeline = "demo", 2, False
        from io import StringIO
        out, sys.stdout = sys.stdout, StringIO()
        try:
            cp.cmd_repair(A)
        finally:
            sys.stdout = out
        _, entries = cp.split_document(ctx.read_text(encoding="utf-8"))
        self.assertEqual(len(entries), 2)                  # trimmed to keep=2
        self.assertIn("manager", entries[-1])              # ledger survived the trim
        segs = list((vault / "projects" / "demo" / "timeline").glob("*.md"))
        self.assertEqual(len(segs), 1)                     # one file: both digests fit in it
        tl = segs[0].read_text(encoding="utf-8")
        self.assertIn("2026-09-20 (morning)", tl)          # the dropped entry reached the timeline
        self.assertIn("2026-09-21 04:45", tl)


if __name__ == "__main__":
    unittest.main()


INTENT_NOTE = textwrap.dedent("""\
    ---
    date: 2026-10-20
    tags: [intent]
    type: intent
    status: active
    project: demo
    owner: user
    ---

    # demo — Intent

    ## What this is
    A demo project.

    ## Decided

    ## Open

    ## Retired
    """)


class DeltaModeTests(VaultTempCase):
    """With projects/<p>/intent.md present the checkpoint carries only pending delta items."""

    def intent(self, extra: str = ""):
        (self.vault / "projects" / "demo" / "intent.md").write_text(INTENT_NOTE + extra, encoding="utf-8")

    def newest(self) -> str:
        return cp.split_document(self.ctx.read_text(encoding="utf-8"))[1][-1]

    def test_new_items_get_ids_and_the_legacy_ledger_is_not_carried(self):
        self.write('## C1\n\n### User Intent\n1. "old"\n\n### Current Goal\nx\n')
        self.intent()
        self.write('## C2\n\n### Intent delta\n- [2026-10-20] I want it fast — source: "fast pls"\n\n### Current Goal\ny\n')
        n = self.newest()
        self.assertIn('- d1 [2026-10-20] I want it fast', n)
        self.assertNotIn('"old"', n)

    def test_pending_items_carry_until_intent_md_cites_them(self):
        self.intent()
        self.write('## C1\n\n### Intent delta\n- [10-20] A\n\n### Current Goal\nx\n')
        self.write('## C2\n\n### Intent delta\n- [10-21] B\n\n### Current Goal\nx\n')
        n = self.newest()
        self.assertIn('- d1 [10-20] A', n)
        self.assertIn('- d2 [10-21] B', n)
        self.assertLess(n.index('d1 '), n.index('d2 '))
        self.intent("- i1 [2026-10-21] I want A. (d1)\n")
        self.write('## C3\n\n### Current Goal\nx\n')
        n = self.newest()
        self.assertNotIn('d1 [10-20] A', n)
        self.assertIn('- d2 [10-21] B', n)

    def test_body_without_a_delta_section_gets_the_placeholder(self):
        self.intent()
        self.write('## C1\n\n### Current Goal\nx\n')
        n = self.newest()
        self.assertIn(cp.DELTA_HEADING, n)
        self.assertIn(cp.DELTA_EMPTY, n)
        self.assertLess(n.index(cp.DELTA_HEADING), n.index("### Current Goal"))

    def test_render_read_points_at_intent_and_skips_the_gap_banner(self):
        self.write('## C1\n\n### User Intent\n1. "old"\n\n### Current Goal\nx\n')
        self.intent()
        self.write('## C2\n\n### Current Goal\ny\n')
        _, entries = cp.split_document(self.ctx.read_text(encoding="utf-8"))
        out = cp.render_read(self.ctx, entries, 1)
        self.assertIn("intent.md", out)
        self.assertNotIn("LEDGER GAP", out)

    def test_repair_does_not_resurrect_the_legacy_ledger_in_delta_mode(self):
        self.write('## C1\n\n### User Intent\n1. "old"\n\n### Current Goal\nx\n')
        self.intent()
        self.write('## C2\n\n### Current Goal\ny\n')
        fixed, notes = cp.repair_document(self.ctx.read_text(encoding="utf-8"), delta=True)
        self.assertEqual(notes, [])
        self.assertNotIn('"old"', cp.split_document(fixed)[1][-1])


class ReadBudgetTests(VaultTempCase):
    """An oversized legacy ledger is cut to its newest items instead of overflowing."""

    def big_entry(self, n_items: int = 40, size: int = 2000) -> str:
        items = "\n".join(f"{i}. [10-{i:02d}] item {i} " + ("x" * size) for i in range(1, n_items + 1))
        return f"## Checkpoint — 2026-10-20 10:00 (big)\n\n### User Intent\n{items}\n\n### Current Goal\nthe goal\n\n### Rebuild List\n- read this\n"

    def test_small_ledger_is_untouched(self):
        e = self.big_entry(3, 10)
        out = cp.render_read(self.ctx, [e], 1, budget=60_000)
        self.assertIn("1. [10-01] item 1", out)
        self.assertNotIn("has outgrown", out)

    def test_oversized_ledger_keeps_the_newest_items_and_the_other_sections(self):
        e = self.big_entry(40, 2000)
        out = cp.render_read(self.ctx, [e], 1, budget=30_000)
        self.assertIn("(ledger: 40 items", out)
        self.assertIn("item 40 ", out)
        self.assertNotIn("item 1 ", out)
        self.assertIn("### Current Goal\nthe goal", out)
        self.assertIn("### Rebuild List", out)
        self.assertIn("checkpoint.py migrate --project demo", out)
        self.assertLess(len(out), 32_000)

    def test_budget_zero_disables_the_cut(self):
        e = self.big_entry(40, 2000)
        out = cp.render_read(self.ctx, [e], 1, budget=0)
        self.assertIn("item 1 ", out)


class MigrateTests(VaultTempCase):
    def migrate(self, force: bool = False, out: str | None = None) -> int:
        class A:
            project = "demo"
        A.force, A.out = force, out
        from io import StringIO
        prev_out, sys.stdout = sys.stdout, StringIO()
        prev_err, sys.stderr = sys.stderr, StringIO()
        try:
            return cp.cmd_migrate(A)
        finally:
            sys.stdout, sys.stderr = prev_out, prev_err

    def test_draft_has_one_block_per_ledger_item_with_verbatim_quotes(self):
        self.write('## C1\n\n### User Intent\n1. [09-13] "make it fast"\n   and keep it simple\n2. "and correct"\n\n### Current Goal\nx\n')
        self.assertEqual(self.migrate(), 0)
        drafts = list((self.vault / "inbox").glob("*-demo-intent-draft.md"))
        self.assertEqual(len(drafts), 1)
        text = drafts[0].read_text(encoding="utf-8")
        self.assertIn("### ledger 1 [09-13]", text)
        self.assertIn('> "make it fast"', text)
        self.assertIn("> and keep it simple", text)
        self.assertIn("### ledger 2", text)
        self.assertEqual(text.count("- statement: "), 2)
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("[[", text)

    def test_refuses_in_delta_mode_unless_forced(self):
        self.write('## C1\n\n### User Intent\n1. "a"\n\n### Current Goal\nx\n')
        (self.vault / "projects" / "demo" / "intent.md").write_text(INTENT_NOTE, encoding="utf-8")
        self.assertEqual(self.migrate(), 1)
        self.assertEqual(self.migrate(force=True), 0)
