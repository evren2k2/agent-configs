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
                     "Shall the cache be per user or shared?)"):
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
        self.assertIn("checkpoint.py write --node <id>", out)

    def test_after_a_compaction_the_rebuild_is_that_one_call(self):
        out = self.hook('{"source":"compact"}')
        self.assertIn("which returns the whole rebuild for the topic you were in", out)
        self.assertNotIn("and its Rebuild List", out)


if __name__ == "__main__":
    unittest.main()
