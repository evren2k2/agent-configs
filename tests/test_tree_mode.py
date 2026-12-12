"""Tree mode: a project with a node tree is rebuilt by topic, not from a serial checkpoint.

The owner, 2026-12-09: "checkpoints currently are very linear ... We will presumably want to
consider context rebuilds that are not serial, but rather nodes on the tree, if we jump from
topic to topic", and a topic set aside should be rebuilt "without carrying it in serial
checkpoints until we return to that node". These pin what that requires of bin/tree.py and
bin/checkpoint.py: the read returns the nodes on the path and the owner's words THEY cite,
its size does not depend on how much the project has recorded elsewhere, and the write
keeps the cursor and shows what has not been filed.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import checkpoint as cp  # noqa: E402
import tree  # noqa: E402


def node(nid, parent, body):
    return (f"---\nid: {nid}\ntitle: The {nid} topic: with a colon\nparent: {parent}\nstatus: active\n"
            f"date: 2026-01-01\ntags: [t]\ntype: concept\n---\n\n# {nid}\n\n{body}\n")


SAID = """---
tags: [agent_util, said-log]
---

# What the owner typed

## 2000-01-01 09:00:00 · session aaaaaaaa

OLD-CITED per user, always

## 2000-01-02 09:00:00 · session aaaaaaaa

OLD-UNCITED go ahead

## 2099-01-01 09:00:00 · session bbbbbbbb

FUTURE-TAIL also make it expire after a day
"""

REPLIES = """---
tags: [agent_util, said-log]
---

## 2000-01-01 09:00:00 · session aaaaaaaa

> REPLY-START """ + "filler " * 200 + """
> ## A heading inside the reply
> Shall the cache be per user or shared?
"""


class TreeCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.proj = self.home / "obsidian_notes/projects/demo"
        (self.proj / "tree").mkdir(parents=True)
        (self.proj / "said").mkdir()
        self.ctx = self.proj / "working-context.md"
        t = self.proj / "tree"
        (t / "root.md").write_text(node("root", "none", "ROOT-BODY holds everywhere (ledger 1)."))
        (t / "cache.md").write_text(node("cache", "root", "CACHE-BODY settled: per user (ledger 3, 5–6; said 2000-01-01 09:00:00)."))
        (t / "cache-expiry.md").write_text(node("cache-expiry", "cache", "EXPIRY-BODY open: how long (ledger 8)."))
        (t / "rollout.md").write_text(node("rollout", "root", "ROLLOUT-BODY staged (ledger 9)."))
        (self.proj / "said/2000-01.md").write_text(SAID.split("## 2099")[0])
        (self.proj / "said/replies").mkdir()
        (self.proj / "said/replies/2000-01.md").write_text(REPLIES)
        (self.proj / "said/2099-01.md").write_text("---\ntags: [agent_util]\n---\n\n## 2099" + SAID.split("## 2099")[1])
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(REPO / "bin/checkpoint.py"), *args], input=stdin, text=True,
                              capture_output=True, timeout=60, env=self.env)

    LEDGER = "### User Intent\n" + "\n".join(f'{i}. [01-0{i}] "ITEM-{i} said"' for i in range(1, 10)) + "\n\n"

    def write(self, *nodes, body="### Current Goal\nINFLIGHT-GOAL\n", ledger=True):
        args = ["write", "--project", "demo", "--no-timeline"]
        for n in nodes:
            args += ["--node", n]
        return self.cli(*args, stdin=(self.LEDGER if ledger else "") + body)

    def read(self, *extra):
        return self.cli("read", "--project", "demo", *extra).stdout


class TreeParsing(TreeCase):
    def test_nodes_paths_and_a_title_with_a_colon(self):
        nodes = tree.load(self.ctx)
        self.assertEqual(set(nodes), {"root", "cache", "cache-expiry", "rollout"})
        self.assertEqual(nodes["cache"]["title"], "The cache topic: with a colon")
        self.assertEqual(tree.root_id(nodes), "root")
        self.assertEqual(tree.path_to(nodes, "cache-expiry"), ["root", "cache", "cache-expiry"])

    def test_a_cycle_in_parent_links_ends_the_walk(self):
        (self.proj / "tree/a.md").write_text(node("a", "b", "x"))
        (self.proj / "tree/b.md").write_text(node("b", "a", "x"))
        self.assertEqual(tree.path_to(tree.load(self.ctx), "a"), ["b", "a"])

    def test_citations_lists_ranges_and_times(self):
        self.assertEqual(tree.ledger_cites("as ruled (ledger 5, 6, 14–16 and 20), later ledger 5 again; Ledger 3-4."),
                         [5, 6, 14, 15, 16, 20, 3, 4])
        self.assertEqual(tree.ledger_cites("no citation in 2026 or item 4"), [])
        self.assertEqual(tree.said_cites("(said 2026-03-04 14:21:07) and said 2026-03-05 09:00, said nothing"),
                         ["2026-03-04 14:21:07", "2026-03-05 09:00"])


class TreeWrite(TreeCase):
    def test_a_checkpoint_must_name_a_node(self):
        p = self.write()
        self.assertEqual(p.returncode, 2)
        self.assertIn("NOT written", p.stderr)
        self.assertIn("root, cache, rollout", p.stderr)          # what to choose from
        self.assertFalse(self.ctx.exists())

    def test_a_name_that_is_not_a_node_is_refused(self):
        p = self.write("cache", "nope")
        self.assertEqual(p.returncode, 2)
        self.assertIn("Not a node: nope", p.stderr)

    def test_the_cursor_and_the_time_are_stamped_under_the_header(self):
        self.assertEqual(self.write("cache", "rollout").returncode, 0)
        _, entries = cp.split_document(self.ctx.read_text())
        self.assertEqual(cp.entry_cursor(entries[-1]), ["cache", "rollout"])
        self.assertRegex(cp.entry_written(entries[-1]), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertTrue(entries[-1].startswith("## Checkpoint"))

    def test_the_next_write_lists_unfiled_messages_and_untouched_nodes(self):
        self.write("cache")
        # the previous checkpoint is given an old time, so both log months count as "since"
        text = self.ctx.read_text()
        self.ctx.write_text(cp._WRITTEN_RE.sub("**Written:** 1999-12-31 00:00:00\n", text))
        old = 946684800                                           # 2000-01-01: before nothing, after 1999
        os.utime(self.proj / "tree/cache.md", (old - 10**6, old - 10**6))
        p = self.write("cache", ledger=False)
        self.assertEqual(p.returncode, 0)
        self.assertIn("owner's messages since the previous checkpoint: 3; cited by a node: 1", p.stdout)
        self.assertIn("said 2000-01-02 09:00:00  OLD-UNCITED", p.stdout)
        self.assertNotIn("OLD-CITED", p.stdout)
        self.assertIn("tree/cache.md has not changed since the previous checkpoint", p.stdout)

    def test_a_project_without_a_tree_is_untouched(self):
        for f in (self.proj / "tree").glob("*.md"):
            f.unlink()
        p = self.write()
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("**Nodes:**", self.ctx.read_text())
        self.assertIn('"ITEM-7 said"', self.read())               # the serial read, whole ledger


class TreeRead(TreeCase):
    def test_the_read_is_the_path_the_words_it_cites_and_what_was_in_flight(self):
        self.write("cache-expiry")
        out = self.read()
        for want in ("ROOT-BODY", "CACHE-BODY", "EXPIRY-BODY", "INFLIGHT-GOAL",
                     "ITEM-1 ", "ITEM-3 ", "ITEM-5 ", "ITEM-6 ", "ITEM-8 ", "OLD-CITED per user",
                     "  | Shall the cache be per user or shared?", "The owner:\nOLD-CITED per user, always"):
            self.assertIn(want, out)
        self.assertNotIn("REPLY-START", out, "a rebuild shows the end of what was answered, not all of it")
        for other in ("ROLLOUT-BODY", "ITEM-9 ", "ITEM-2 ", "ITEM-4 ", "ITEM-7 ", "OLD-UNCITED", "### User Intent"):
            self.assertNotIn(other, out, "another topic's content must not be in this rebuild")
        self.assertLess(out.index("ROOT-BODY"), out.index("CACHE-BODY"))
        self.assertLess(out.index("CACHE-BODY"), out.index("EXPIRY-BODY"))

    def test_a_record_not_yet_filed_into_the_tree_is_called_incomplete(self):
        """A project that gets a tree before its record is filed (flop-theory: 36 nodes, none
        citing its record) must not get a rebuild that reads as complete."""
        self.write("cache")
        self.assertIn("3 of the 9 record items are cited by NO node", self.read())     # 2, 4, 7
        self.assertNotIn("treat this rebuild as incomplete", self.read())
        for f in ("cache", "cache-expiry", "rollout"):
            (self.proj / f"tree/{f}.md").write_text(node(f, "root" if f != "cache-expiry" else "cache", "no citations"))
        out = self.read()
        self.assertIn("8 of the 9 record items are cited by NO node", out)
        self.assertIn("treat this rebuild as incomplete", out)

    def test_what_the_owner_typed_after_the_checkpoint_is_shown_as_unfiled(self):
        self.write("cache")
        out = self.read()
        self.assertIn("Typed by the owner since the checkpoint", out)
        self.assertIn("FUTURE-TAIL also make it expire after a day", out)
        self.assertEqual(out.count("OLD-UNCITED"), 0)

    def test_another_topic_is_rebuilt_on_request_without_a_checkpoint_about_it(self):
        self.write("cache")
        out = self.read("--node", "rollout")
        self.assertIn("ROLLOUT-BODY", out)
        self.assertIn("ITEM-9 ", out)
        self.assertNotIn("CACHE-BODY", out)
        self.assertNotIn("INFLIGHT-GOAL", out)                    # that state belongs to the cache topic
        self.assertIn("written in: cache", out)

    def test_an_unknown_node_falls_back_to_the_root_and_says_so(self):
        self.write("cache")
        out = self.read("--node", "gone")
        self.assertIn("NOT A NODE: gone", out)
        self.assertIn("ROOT-BODY", out)

    def test_named_pieces_of_the_record(self):
        self.write("cache")
        out = self.read("--items", "2, 7-8, 2000-01-02 09:00")
        for want in ("ITEM-2 ", "ITEM-7 ", "ITEM-8 ", "OLD-UNCITED go ahead"):
            self.assertIn(want, out)
        self.assertNotIn("ITEM-3 ", out)
        self.assertIn("Not found: ledger 44", self.read("--items", "44"))

    def test_a_named_log_entry_comes_with_the_whole_message_it_answered(self):
        self.write("cache")
        out = self.read("--items", "2000-01-01 09:00:00")
        for want in ("REPLY-START", "## A heading inside the reply", "Shall the cache be per user or shared?",
                     "The owner:\nOLD-CITED per user, always"):
            self.assertIn(want, out)

    def test_the_rebuild_does_not_grow_with_what_other_topics_have_recorded(self):
        """The scaling rule: a project of arbitrary size. 400 more record items, 60 more
        nodes and a year of messages, none of them on this topic, must not change the read."""
        self.write("cache-expiry")
        before = self.read()
        big = "### User Intent\n" + "\n".join(f'{i}. [02-01] "ITEM-{i} ' + "w" * 300 + '"' for i in range(10, 410)) + "\n\n"
        self.cli("write", "--project", "demo", "--no-timeline", "--node", "cache-expiry",
                 stdin=big + "### Current Goal\nINFLIGHT-GOAL\n")
        for i in range(60):
            (self.proj / f"tree/other-{i}.md").write_text(node(f"other-{i}", "rollout", f"OTHER {i} " + "x" * 3000 + f" (ledger {10 + i})"))
        for m in range(1, 13):
            (self.proj / f"said/1998-{m:02d}.md").write_text(
                "---\ntags: [agent_util]\n---\n" + "".join(f"\n## 1998-{m:02d}-{d:02d} 10:00:00 · session cccccccc\n\n" + "y" * 2000 + "\n" for d in range(1, 28)))
        after = self.read()
        self.assertGreater(len(self.ctx.read_text()), 120_000)
        self.assertNotIn("ITEM-200 ", after)
        self.assertNotIn("OTHER 3 ", after)
        self.assertLess(abs(len(after) - len(before)), 400, "only the counts in the header lines may differ")

    def test_a_rebuild_that_cannot_fit_says_what_it_left_out(self):
        (self.proj / "tree/root.md").write_text(node("root", "none", "ROOT-BODY (ledger 1–9)."))
        long_ledger = "### User Intent\n" + "\n".join(f'{i}. [01-01] "ITEM-{i} ' + "w" * 900 + '"' for i in range(1, 10)) + "\n\n"
        self.cli("write", "--project", "demo", "--no-timeline", "--node", "root", stdin=long_ledger + "### Current Goal\ng\n")
        out = self.read("--budget", "6000")
        self.assertLessEqual(len(out), 6000)
        self.assertRegex(out, r"… \d+ more cited by the nodes closer to the root did not fit")
        self.assertIn("--items", out)


class AnsweredPart(unittest.TestCase):
    """How much of the message the owner answered a rebuild shows. It was a fixed 400
    characters, picked without looking: on a month of transcripts that held the numbered
    list being answered in 28% of cases. The excerpt now follows the reply's structure."""

    def test_it_starts_at_the_last_numbered_list(self):
        r = "Findings.\n\n" + "prose " * 300 + "\n\nTwo things to decide:\n\n1. Commit?\n2. Keep the log?\n   detail line\n3. Floor?\n"
        part, cut = tree.answered_part(r)
        self.assertTrue(cut)
        self.assertTrue(part.startswith("1. Commit?"))
        self.assertIn("3. Floor?", part)

    def test_a_heading_before_the_list_is_included(self):
        r = "## Results\n" + "x " * 400 + "\n\n## Decisions for you\n\nintro\n\n1. A?\n2. B?\n\nclosing remark\n"
        part, _ = tree.answered_part(r)
        self.assertTrue(part.startswith("## Decisions for you"))
        self.assertIn("closing remark", part)

    def test_a_short_reply_is_shown_whole(self):
        self.assertEqual(tree.answered_part("Shall I go ahead?"), ("Shall I go ahead?", False))

    def test_without_structure_it_is_the_last_lines_and_never_more_than_the_cap(self):
        r = "\n".join(f"line {i} " + "w" * 60 for i in range(200))
        part, cut = tree.answered_part(r)
        self.assertTrue(cut)
        self.assertLessEqual(len(part), tree.ANSWERED_TAIL)
        self.assertTrue(part.startswith("line "), "the cut lands on a line start")
        long_list = "intro\n\n" + "\n".join(f"{i}. " + "q" * 200 for i in range(1, 40))
        self.assertLessEqual(len(tree.answered_part(long_list)[0]), tree.ANSWERED_CAP)


class QuotesAreChecked(TreeCase):
    """A node line that quotes the owner next to its citation already holds the words: the
    rebuild does not reprint the message (one message was being printed whole under three
    nodes) and instead checks the quote against the source, so a record written by an
    agent stays grounded in what the owner typed."""

    def setUp(self):
        super().setUp()
        self.write("cache")

    def test_a_quoted_message_is_not_reprinted_and_an_unquoted_one_is(self):
        self.assertIn("The owner:\nOLD-CITED per user, always", self.read())       # cited, not quoted
        (self.proj / "tree/cache.md").write_text(node("cache", "root",
            'CACHE-BODY settled: the owner wants it "per user,\n  always" (said 2000-01-01 09:00:00).'))
        out = self.read()
        self.assertNotIn("The owner:\nOLD-CITED", out)
        self.assertIn("checked against the source, so not repeated here (1): said 2000-01-01 09:00:00", out)
        self.assertNotIn("QUOTE NOT FOUND", out)

    def test_a_quote_the_owner_never_typed_is_reported_in_the_rebuild_and_at_the_write(self):
        (self.proj / "tree/cache.md").write_text(node("cache", "root",
            '- The owner wants it "shared between all users" (said 2000-01-01 09:00:00).\n'
            '- Another line with "a quotation that cites nothing" is left alone.'))
        out = self.read()
        self.assertIn("QUOTE NOT FOUND in what it is cited from (1)", out)
        self.assertIn('cache: "shared between all users" is not in said 2000-01-01 09:00:00', out)
        self.assertNotIn("a quotation that cites nothing\" is not in", out)
        self.assertIn("The owner:\nOLD-CITED per user, always", out, "an unverified quote does not hide the message")
        p = self.write("cache", ledger=False)
        self.assertIn('QUOTE NOT FOUND in what it is cited from: cache: "shared between all users"', p.stdout)

    def test_record_items_follow_the_same_rule_and_elided_quotes_match(self):
        (self.proj / "tree/rollout.md").write_text(node("rollout", "root",
            'Staged: "[01-09] ... ITEM-9 said" (ledger 9); and unquoted (ledger 7).'))
        out = self.read("--node", "rollout")
        self.assertIn("not repeated here (1): ledger 9", out)
        self.assertNotIn('9. [01-09] "ITEM-9 said"', out)
        self.assertIn('7. [01-07] "ITEM-7 said"', out)


class SecondLookAndTrial(TreeCase):
    def backdate(self, stamp):
        """Give the newest checkpoint an earlier time, so log entries fall after it."""
        text = self.ctx.read_text()
        i = text.rfind("**Written:**")
        self.ctx.write_text(text[:i] + cp._WRITTEN_RE.sub(f"**Written:** {stamp}\n", text[i:], count=1))

    def timeline(self):
        return "\n".join(f.read_text() for f in cp.timeline_files(self.ctx))

    def write_tl(self, *nodes):
        args = ["write", "--project", "demo"]
        for n in nodes:
            args += ["--node", n]
        return self.cli(*args, stdin="### Current Goal\ng\n")

    def test_messages_the_writer_left_unfiled_are_shown_once_more(self):
        """The writer's judgement that a message is not standing is the one place a statement
        can drop out of every rebuild; the next reader sees the list again."""
        self.write("cache"); self.backdate("1999-12-31 00:00:00")
        self.write("cache", ledger=False); self.backdate("2000-06-01 00:00:00")
        out = self.read()
        self.assertIn("Typed by the owner before the checkpoint and cited by no node (1;", out)
        self.assertIn("said 2000-01-02 09:00:00  OLD-UNCITED go ahead", out)
        block = out[out.index("Typed by the owner before the checkpoint"):out.index("Typed by the owner since")]
        self.assertNotIn("OLD-CITED", block)                      # that one is filed
        self.assertNotIn("FUTURE-TAIL", block)                    # that one came after

    def test_an_entry_appended_by_hand_does_not_hide_what_was_typed_since(self):
        self.write("cache")
        with self.ctx.open("a") as f:
            f.write("\n---CHECKPOINT---\n\n## Checkpoint — by hand\n\n### Current Goal\nno stamp, no nodes\n")
        out = self.read()
        self.assertIn("FUTURE-TAIL also make it expire after a day", out)

    def test_each_checkpoint_leaves_its_counts_in_the_timeline_and_trial_adds_them_up(self):
        self.write_tl("cache"); self.backdate("1999-12-31 00:00:00")
        old = 946684800
        os.utime(self.proj / "tree/cache.md", (old - 10**6, old - 10**6))
        self.write_tl("cache")
        self.assertRegex(self.timeline(), r"tree: nodes=cache said=3 cited=1 prev_said=0 prev_cited=0 untouched=1")
        (self.proj / "tree/rollout.md").write_text(node("rollout", "root", "filed late (said 2000-01-02 09:00)"))
        self.write_tl("rollout")
        self.assertRegex(self.timeline(), r"tree: nodes=rollout said=\d+ cited=\d+ prev_said=2 prev_cited=2 untouched=0")   # the 2099 entry is after it
        self.assertEqual(self.cli("miss", "--project", "demo", "--node", "cache", "the", "expiry", "rule").returncode, 0)
        rep = self.cli("trial", "--project", "demo").stdout
        self.assertIn("tree checkpoints: 3", rep)
        self.assertIn("counted again at the following checkpoint: 2 of 2 cited", rep)
        self.assertIn("checkpoints naming a node that had not changed: 1", rep)
        self.assertIn("rebuilds that lacked something (MISS): 1", rep)
        self.assertIn("- cache: the expiry rule", rep)


def needing(nid, parent, needs, body):
    return node(nid, parent, body).replace("status: active\n", f"status: active\nneeds: {needs}\n", 1)


class TreeNeeds(TreeCase):
    """A topic often rests on what a node in another branch settled, and the path from the root
    does not pass through it (the flop-theory agent, 2026-12-12: "Work on a leaf usually needs
    what a sibling settled"). `needs:` names such nodes; the rebuild prints what is settled there."""

    ROLLOUT = ("## Question\nROLLOUT-QUESTION\n\n## Settled so far (in stages)\n- ROLLOUT-SETTLED staged "
               '"ITEM-9 said" (ledger 9); also ledger 7.\n\n## Open\n1. ROLLOUT-OPEN\n\n## State\nROLLOUT-STATE\n')

    def setUp(self):
        super().setUp()
        t = self.proj / "tree"
        (t / "rollout.md").write_text(needing("rollout", "root", "[cache]", self.ROLLOUT))
        (t / "cache-expiry.md").write_text(needing("cache-expiry", "cache", "[rollout, cache, cache-expiry]",
                                                   "EXPIRY-BODY open: how long (ledger 8)."))
        self.write("cache-expiry")

    def test_what_a_needed_node_settled_is_printed_and_the_rest_of_it_is_not(self):
        out = self.read()
        self.assertIn("Needed by cache-expiry: tree/rollout.md", out)
        self.assertIn("ROLLOUT-SETTLED", out)
        for other in ("ROLLOUT-QUESTION", "ROLLOUT-OPEN", "ROLLOUT-STATE"):
            self.assertNotIn(other, out)
        self.assertIn("what is settled in the nodes they need", out)
        self.assertLess(out.index("EXPIRY-BODY"), out.index("ROLLOUT-SETTLED"))
        self.assertLess(out.index("ROLLOUT-SETTLED"), out.index("INFLIGHT-GOAL"))

    def test_a_node_on_the_path_or_itself_is_not_printed_twice_and_needs_are_one_step(self):
        out = self.read()
        self.assertEqual(out.count("CACHE-BODY"), 1)             # cache is an ancestor, already there
        self.assertEqual(out.count("EXPIRY-BODY"), 1)
        self.assertEqual(out.count("Needed by"), 1)              # rollout needs cache: not followed
        self.assertIn("Needed by rollout: tree/cache.md", self.read("--node", "rollout"))   # off ITS path: shown there

    def test_a_branch_declares_a_need_once_for_all_its_leaves(self):
        t = self.proj / "tree"
        (t / "cache-expiry.md").write_text(node("cache-expiry", "cache", "EXPIRY-BODY"))
        (t / "cache.md").write_text(needing("cache", "root", "rollout", "CACHE-BODY"))
        out = self.read()
        self.assertIn("Needed by cache: tree/rollout.md", out)
        self.assertIn("ROLLOUT-SETTLED", out)

    def test_the_words_a_needed_section_cites_are_checked_and_printed_like_any_other(self):
        out = self.read()
        self.assertIn("ITEM-7 said", out)                        # cited without a quote: printed
        self.assertNotIn('9. [01-09]', out)                      # quoted in the section: checked, not reprinted
        self.assertIn("ledger 9", out.split("Quoted in the nodes above")[1].split("\n")[0])

    def test_a_need_that_names_no_node_is_reported_in_the_read_and_at_the_write(self):
        (self.proj / "tree/cache-expiry.md").write_text(needing("cache-expiry", "cache", "rolout", "EXPIRY-BODY"))
        self.assertIn("NEEDS A NODE THAT DOES NOT EXIST: rolout (named by cache-expiry)", self.read())
        self.assertIn("NEEDS A NODE THAT DOES NOT EXIST: rolout (named by cache-expiry)", self.write("cache-expiry").stdout)

    def test_a_needed_node_with_nothing_settled_says_so(self):
        (self.proj / "tree/rollout.md").write_text(node("rollout", "root", "## Open\n1. ROLLOUT-OPEN\n"))
        out = self.read()
        self.assertIn("nothing under `## Settled so far`", out)
        self.assertNotIn("ROLLOUT-OPEN", out)

    def test_needed_nodes_that_do_not_fit_are_named_and_the_path_is_still_whole(self):
        t = self.proj / "tree"
        for i in range(4):
            (t / f"big{i}.md").write_text(node(f"big{i}", "root", f"## Settled so far\nBIG{i} " + "w" * 1500 + "\n"))
        (t / "cache-expiry.md").write_text(needing("cache-expiry", "cache", "[big0, big1, big2, big3]", "EXPIRY-BODY"))
        out = self.read("--budget", "6000")
        self.assertLessEqual(len(out), 6000)
        self.assertIn("BIG0", out)
        self.assertNotIn("BIG3", out)
        self.assertRegex(out, r"Needed, and left out for room \(\d\): .*big3")
        for whole in ("ROOT-BODY", "CACHE-BODY", "EXPIRY-BODY"):
            self.assertIn(whole, out)

    def test_a_project_that_names_no_needs_reads_as_before(self):
        t = self.proj / "tree"
        (t / "cache-expiry.md").write_text(node("cache-expiry", "cache", "EXPIRY-BODY"))
        (t / "rollout.md").write_text(node("rollout", "root", self.ROLLOUT))
        out = self.read()
        self.assertNotIn("Needed", out)
        self.assertNotIn("the nodes they need", out)


class FrictionFromTheFirstMigration(TreeCase):
    """What the flop-theory agent met when it moved a project onto a tree (2026-12-12)."""

    def test_a_quote_that_runs_across_the_owners_own_quotation_marks_is_found(self):
        (self.proj / "tree/root.md").write_text(node("root", "none", 'Wording: “the "cells" wording is fine for now” (ledger 1).'))
        self.cli("write", "--project", "demo", "--no-timeline", "--node", "root",
                 stdin='### User Intent\n1. [01-01] *"i think the \\"cells\\" wording is fine for now, keep it"*\n\n### Current Goal\ng\n')
        out = self.read()
        self.assertNotIn("QUOTE NOT FOUND", out)
        self.assertIn("so not repeated here (1): ledger 1", out)

    def test_the_first_read_after_a_project_gets_its_tree_still_shows_what_was_typed_since(self):
        away = self.proj / "tree-away"
        (self.proj / "tree").rename(away)                        # the checkpoint predates the tree: no write time
        self.cli("write", "--project", "demo", "--no-timeline", stdin=self.LEDGER + "### Current Goal\ng\n")
        away.rename(self.proj / "tree")
        self.assertIsNone(cp.entry_written(cp.split_document(self.ctx.read_text())[1][-1]))
        out = self.read()
        self.assertIn("FUTURE-TAIL", out)
        self.assertIn("carries no write time", out)

    def test_named_items_that_do_not_fit_are_said_first_and_named(self):
        long_ledger = "### User Intent\n" + "\n".join(f'{i}. [01-01] "ITEM-{i} ' + "w" * 900 + '"' for i in range(1, 10)) + "\n\n"
        self.cli("write", "--project", "demo", "--no-timeline", "--node", "root", stdin=long_ledger + "### Current Goal\ng\n")
        out = self.read("--items", "1-9", "--budget", "4000")
        self.assertLessEqual(len(out), 4000)
        self.assertRegex(out, r"\AINCOMPLETE: 3 of 9 shown; 6 did not fit in one result\. Ask again for: 4, 5, 6, 7, 8, 9\n")
        self.assertFalse(self.read("--items", "1-2", "--budget", "4000").startswith("INCOMPLETE"))

    def test_a_node_over_its_budget_is_reported_however_it_was_written(self):
        t = self.proj / "tree"
        (t / "cache.md").write_text(node("cache", "root", "CACHE-BODY " + "w" * 6100))        # no editing tool involved
        (t / "rollout.md").write_text(node("rollout", "root", "ROLLOUT-BODY " + "w" * 6100))
        w = self.write("cache-expiry").stdout
        self.assertIn("OVER BUDGET: tree/cache.md is 6,", w)
        self.assertIn("OVER BUDGET: tree/rollout.md is 6,", w)       # the write looks at every node
        r = self.read()
        self.assertIn("OVER BUDGET: tree/cache.md", r)
        self.assertNotIn("tree/rollout.md is", r)                    # the read only at the path it prints
        hook = (REPO / "hooks/validate-vault-write.sh").read_text()
        self.assertIn(f'-gt {tree.NODE_BUDGET}', hook, "the hook and the script must hold the same budget")

    def test_words_given_as_the_owners_with_no_citation_are_listed_at_the_write(self):
        (self.proj / "tree/cache.md").write_text(node("cache", "root",
            'The owner wants it "fast enough for daily use".\n\nThe log says "file not found at all".\n\n'
            'Per user: "OLD-CITED per user, always" (said 2000-01-01 09:00:00).'))
        w = self.write("cache").stdout
        self.assertIn("1 quoted passage(s) given as the owner's stand in a block that cites nothing", w)
        self.assertIn('cache: "fast enough for daily use"', w)
        self.assertNotIn("file not found at all", w)

    def test_several_topics_in_one_read_share_the_path(self):
        self.write("cache")
        out = self.read("--node", "cache-expiry, rollout")
        self.assertIn("Nodes: cache-expiry, rollout.", out)
        for once in ("ROOT-BODY", "CACHE-BODY", "EXPIRY-BODY", "ROLLOUT-BODY"):
            self.assertEqual(out.count(once), 1, once)


class WhatTheOwnerHasNotRead(TreeCase):
    """The owner, 2026-12-12: "the important things are that I read a statement"; and "i should
    not have to go read an entire file, repetitively, one by one". One list, confirmed in bulk,
    and only the lines that were shown."""

    def setUp(self):
        super().setUp()
        t = self.proj / "tree"
        (t / "cache.md").write_text(node("cache", "root",
            "## Settled so far\n- Per user: \"OLD-CITED per user, always\" (said 2000-01-01 09:00:00). *unconfirmed*\n"
            "- READ-ALREADY shared plans too.\n- *unconfirmed, the agent's reading:* SECOND-LINE expiry is a day.\n"))
        (t / "rollout.md").write_text(node("rollout", "root", "- THIRD-LINE staged by region. *unconfirmed*\n"))

    def listing(self, *extra):
        import re
        out = self.cli("unconfirmed", "--project", "demo", *extra).stdout
        return out, re.search(r"List `([0-9a-f]{8})`", out).group(1)

    def test_one_numbered_list_grouped_by_node_and_nothing_else_of_the_nodes(self):
        out, _ = self.listing()
        self.assertIn("lines not yet read by the owner (3)", out)
        self.assertRegex(out, r"## \[\[cache\]\].*\n\n1\. Per user: .*\n2\. SECOND-LINE expiry is a day\.\n\n## \[\[rollout\]\].*\n\n3\. THIRD-LINE")
        self.assertNotIn("READ-ALREADY", out)
        self.assertNotIn("unconfirmed*", out)

    def test_confirming_clears_the_listed_marks_except_the_ones_held_back(self):
        _, tok = self.listing()
        p = self.cli("confirm", "--project", "demo", "--list", tok, "--except", "2")
        self.assertIn("confirmed 2 line(s); 1 left marked", p.stdout)
        cache = (self.proj / "tree/cache.md").read_text()
        self.assertIn('always" (said 2000-01-01 09:00:00).\n', cache)
        self.assertIn("*unconfirmed, the agent's reading:* SECOND-LINE", cache)
        self.assertIn("READ-ALREADY", cache)
        self.assertNotIn("unconfirmed", (self.proj / "tree/rollout.md").read_text())
        self.assertIn("(1)", self.listing()[0])

    def test_a_line_that_changed_after_the_list_was_printed_is_not_confirmed(self):
        _, tok = self.listing()
        f = self.proj / "tree/rollout.md"
        f.write_text(f.read_text().replace("by region", "by customer"))
        p = self.cli("confirm", "--project", "demo", "--list", tok)
        self.assertEqual(p.returncode, 2)
        self.assertIn("NOTHING changed", p.stderr)
        self.assertIn("*unconfirmed*", f.read_text())
        self.assertIn("*unconfirmed*", (self.proj / "tree/cache.md").read_text())

    def test_the_page_is_a_vault_note_and_follows_the_confirmation(self):
        p = self.cli("unconfirmed", "--project", "demo", "--page")
        page = self.proj / "unconfirmed.md"
        self.assertIn(str(page), p.stdout)
        text = page.read_text()
        self.assertTrue(text.startswith("---\ndate: "))
        self.assertIn("tags: [agent_util, node-tree]", text)
        self.assertIn("[[cache]]", text)
        import re
        self.cli("confirm", "--project", "demo", "--list", re.search(r"list ([0-9a-f]{8})", p.stdout).group(1))
        self.assertIn("Nothing is waiting.", page.read_text())
        self.assertEqual(set(tree.load(self.ctx)), {"root", "cache", "cache-expiry", "rollout"})   # the page is not a node


class TreeGuards(TreeCase):
    def test_a_project_with_an_intent_note_stays_out_of_tree_mode(self):
        """Delta mode (approve, then append to intent.md) and tree mode (record unconfirmed in a
        node) claim the same statements with opposite procedures; the combination is not
        designed, so adding a tree/ folder to such a project must not switch it over."""
        (self.proj / "intent.md").write_text("# I\n\n## What this is\nx\n")
        self.assertFalse(cp.tree_mode(self.ctx))
        self.assertEqual(self.write().returncode, 0)                 # no --node demanded
        self.assertNotIn("rebuild by topic", self.read())

    def test_a_node_without_a_parent_is_reported_as_a_second_root(self):
        (self.proj / "tree/stray.md").write_text("---\nid: stray\ntitle: no parent given\n---\n\n# stray\n")
        p = self.write("cache")
        self.assertIn("MORE THAN ONE ROOT in the tree: root, stray", p.stdout)
        self.assertIn("MORE THAN ONE ROOT: root, stray", self.read())

    def test_editing_the_preamble_does_not_repeat_the_digest_in_the_timeline(self):
        self.cli("write", "--project", "demo", "--node", "cache", stdin="### Current Goal\ng\n")
        for _ in range(3):                                           # what the Write/Edit hook runs
            self.cli("timeline", "--file", str(self.ctx))
        text = "\n".join(f.read_text() for f in cp.timeline_files(self.ctx))
        self.assertEqual(text.count("Checkpoint — "), 1)


class TreeHookLines(TreeCase):
    def hook(self, stdin=""):
        cwd = self.home / "demo"
        cwd.mkdir(exist_ok=True)
        self.write("cache")
        return subprocess.run(["bash", str(REPO / "hooks/session-start.sh"), "project"], input=stdin, text=True,
                              capture_output=True, timeout=30, cwd=cwd, env=self.env).stdout

    def test_session_start_says_one_call_rebuilds_the_topic(self):
        out = self.hook()
        self.assertIn("rebuilds the topic last worked in, in one call", out)
        self.assertIn("checkpoint.py write --project demo --node <id>", out)   # without --project it would go to agent/

    def test_after_a_compaction_the_rebuild_is_that_one_call(self):
        out = self.hook('{"source":"compact"}')
        self.assertIn("which returns the whole rebuild for the topic you were in", out)
        self.assertNotIn("and its Rebuild List", out)


if __name__ == "__main__":
    unittest.main()
