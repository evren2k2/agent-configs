"""Every hook and vault tool result must stay inline for a vault of any size.

Claude Code replaces an oversized result with a preview and a file path, and the agent
then spends more calls reading the file back (measured 2026-11-06 to 12-09: the rtlgen
project listing was 193k characters and overflowed on every call; checkpoint reads were
58k to 131k). The rule these tests pin: collapse what can be collapsed, and always say
what was left out with a marker that starts with the ellipsis.

Run from repo root:  python3 -m unittest tests.test_output_budget -v
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import checkpoint as cp   # noqa: E402
import vault              # noqa: E402

_spec = importlib.util.spec_from_file_location("vault_mcp", REPO / "bin/vault-mcp.py")
mcp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mcp)


def note(i, folder):
    return {"key": f"n{i}", "path": f"projects/p/{folder}/n{i}.md", "title": "t" * 60, "type": "concept",
            "status": "active", "tags": ["a", "b"], "in": 1, "out": 2, "frontmatter_project_match": True}


def listing(folders: dict) -> dict:
    groups = [{"folder": f, "count": n, "notes": [note(i, f) for i in range(n)]} for f, n in folders.items()]
    return {"project": "p", "total": sum(folders.values()), "depth": 1, "folder_only_count": 0, "groups": groups}


class ShrinkJsonTests(unittest.TestCase):
    def test_a_result_that_fits_is_untouched(self):
        obj = {"a": [1, 2, 3]}
        self.assertEqual(mcp.shrink_json(obj, 1000), {"a": [1, 2, 3]})

    def test_the_longest_list_loses_its_tail_and_says_how_much(self):
        obj = {"in": ["x" * 50 for _ in range(100)], "out": ["y"]}
        mcp.shrink_json(obj, 1000)
        text = mcp._dump(obj)
        self.assertLessEqual(len(text), 1000)
        self.assertEqual(obj["out"], ["y"])
        self.assertTrue(obj["in"][-1].startswith("… "))
        self.assertEqual(len(obj["in"]) - 1 + int(obj["in"][-1].split()[1]), 100, "kept + left out = all")
        json.loads(text)

    def test_entries_go_before_whole_groups(self):
        obj = [{"g": i, "items": ["z" * 40 for _ in range(30)]} for i in range(5)]
        mcp.shrink_json(obj, 3000)
        self.assertEqual(len(obj), 5, "no group may vanish while its entries can still be shortened")
        self.assertLessEqual(len(mcp._dump(obj)), 3000)

    def test_with_no_list_left_the_longest_string_is_cut(self):
        obj = {"title": "t", "first_paragraph": "p" * 5000}
        mcp.shrink_json(obj, 1000)
        self.assertLessEqual(len(mcp._dump(obj)), 1000)
        self.assertTrue(obj["first_paragraph"].endswith("…"))

    def test_fit_cuts_plain_text_at_a_line_end_and_says_so(self):
        text = "\n".join("line %d" % i for i in range(20000))
        out = mcp._fit(text, 5000)
        self.assertLessEqual(len(out), 5000 + 200)
        self.assertIn("… [result cut:", out.splitlines()[-1])
        self.assertEqual(mcp._fit("short", 5000), "short")


class BoundedToolTests(unittest.TestCase):
    def test_every_dispatch_goes_through_the_bound(self):
        src = (REPO / "bin/vault-mcp.py").read_text(encoding="utf-8")
        body = src[src.index("def on_call_tool"):src.index("def _bounded")]
        self.assertEqual(body.count("return self.tool_"), 0, "a tool result returned without _bounded")
        self.assertIn("return self._bounded(self.tool_checkpoint(arguments))", body)

    def test_an_oversized_json_result_stays_valid_json_under_the_budget(self):
        srv = mcp.__dict__[next(k for k, v in vars(mcp).items()
                                if isinstance(v, type) and hasattr(v, "_bounded"))].__new__(
            next(v for v in vars(mcp).values() if isinstance(v, type) and hasattr(v, "_bounded")))
        big = json.dumps([{"path": f"a/{i}.md", "text": "w" * 400} for i in range(500)], indent=2)
        out = srv._bounded({"content": [{"type": "text", "text": big}]})["content"][0]["text"]
        self.assertLessEqual(len(out), mcp.TOOL_BUDGET)
        self.assertTrue(json.loads(out)[-1].startswith("… "))

    def test_oversized_text_is_cut_with_a_note(self):
        srv = next(v for v in vars(mcp).values() if isinstance(v, type) and hasattr(v, "_bounded")).__new__(
            next(v for v in vars(mcp).values() if isinstance(v, type) and hasattr(v, "_bounded")))
        out = srv._bounded({"content": [{"type": "text", "text": "row\n" * 50000}]})["content"][0]["text"]
        self.assertLessEqual(len(out), mcp.TOOL_BUDGET + 200)
        self.assertIn("… [result cut:", out)


class ProjectListingTests(unittest.TestCase):
    def test_the_largest_folders_become_counts_until_it_fits(self):
        r = vault.fit_project(listing({"(root)": 5, "logs": 300, "as-built": 200, "decisions": 8}), 8000)
        by = {g["folder"]: g for g in r["groups"]}
        self.assertNotIn("notes", by["logs"])
        self.assertTrue(by["logs"]["collapsed"])
        self.assertEqual(by["logs"]["count"], 300)
        self.assertIn("notes", by["decisions"], "small folders stay listed")
        self.assertIn('folder="<folder>"', r["note"])
        self.assertLessEqual(len(json.dumps(r, separators=(",", ":"))), 8000)

    def test_a_listing_that_fits_is_unchanged(self):
        r = vault.fit_project(listing({"(root)": 3, "logs": 4}), 40000)
        self.assertNotIn("note", r)
        self.assertTrue(all("notes" in g for g in r["groups"]))

    def test_too_many_folders_end_in_an_ellipsis_entry(self):
        r = vault.fit_project(listing({f"folder-{i:04d}": 2 for i in range(3000)}), 8000)
        last = r["groups"][-1]
        self.assertEqual(last["folder"], "…")
        self.assertEqual(last["more_folders"] + len(r["groups"]) - 1, 3000, "shown + left out = all folders")
        self.assertEqual(last["notes"], 2 * last["more_folders"])
        self.assertLessEqual(len(json.dumps(r, separators=(",", ":"))), 8000)


class CheckpointReadBudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "projects/demo"
        self.dir.mkdir(parents=True)
        self.ctx = self.dir / "working-context.md"

    def test_the_budget_is_under_the_inline_threshold(self):
        self.assertLess(cp.DEFAULT_BUDGET, 50_000, "Claude Code spills a text result over 50,000 characters")

    def test_a_huge_pending_buffer_is_cut_to_its_newest_items(self):
        (self.dir / "intent.md").write_text("# I\n\n## What this is\nx\n", encoding="utf-8")
        items = "\n".join(f"- d{i} [2026-11-01] statement {i} " + "s" * 300 for i in range(1, 401))
        entry = (f"## Checkpoint — 2026-12-09 10:00 (t)\n\n### Intent delta\n{items}\n\n"
                 "### Current Goal\nGOAL-LINE\n\n### Rebuild List\nREBUILD-LINE\n")
        out = cp.render_read(self.ctx, [entry], 1)
        self.assertLessEqual(len(out), cp.DEFAULT_BUDGET)
        self.assertIn("d400 ", out, "the newest item must survive")
        self.assertNotIn("- d1 [", out)
        self.assertIn("(pending intent: 400 items", out)
        self.assertIn("…", out)
        self.assertIn("GOAL-LINE", out)
        self.assertIn("REBUILD-LINE", out, "sections after the buffer must not be the part that is lost")
        self.assertFalse(out.startswith("… ["), "the head must not be cut when the buffer alone was the excess")

    def test_many_long_entries_keep_the_newest_and_say_what_is_missing(self):
        entries = [f"## Checkpoint — 2026-12-0{i} (t)\n\n### Progress\n" + ("p" * 99 + "\n") * 300 + f"END-{i}\n"
                   for i in range(1, 6)]
        out = cp.render_read(self.ctx, entries, 5)
        self.assertLessEqual(len(out), cp.DEFAULT_BUDGET + 300)
        self.assertTrue(out.startswith("… ["))
        self.assertIn("END-5", out)


class WriteSideBoundTests(unittest.TestCase):
    """The owner's rule (2026-12-09): for a file or checkpoint of arbitrary size the harness
    must still work, and bounding only what is read does not achieve that — the longer file
    is still there to be read. These pin the bounds applied when things are written."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.proj = self.home / "obsidian_notes/projects/demo"
        self.proj.mkdir(parents=True)
        self.ctx = self.proj / "working-context.md"

    def write(self, body):
        return subprocess.run([sys.executable, str(REPO / "bin/checkpoint.py"), "write", "--project", "demo",
                               "--no-timeline"], input=body, text=True, capture_output=True, timeout=60,
                              env={"HOME": str(self.home), "PATH": __import__("os").environ["PATH"]})

    def test_the_ledger_is_stored_once_however_many_entries_are_kept(self):
        ledger = "\n".join(f'{i}. [12-0{i % 9 + 1}] "quote {i} ' + "q" * 400 + '"' for i in range(1, 41))
        self.assertEqual(self.write(f"### User Intent\n{ledger}\n\n### Current Goal\nfirst\n").returncode, 0)
        for k in range(2, 7):
            self.assertEqual(self.write(f"### Current Goal\nwrite {k}\n").returncode, 0)
        text = self.ctx.read_text(encoding="utf-8")
        _, entries = cp.split_document(text)
        self.assertEqual(len(entries), 5)
        self.assertEqual(text.count('"quote 7 '), 1, "the record must live in the newest entry only")
        self.assertIn('"quote 7 ', entries[-1])
        self.assertEqual([cp.intent_body(e) for e in entries[:-1]], [cp.CARRIED_NOTE] * 4)
        self.assertLess(len(text), 2 * len(ledger), "the file must not be one copy per kept entry")
        self.assertEqual(cp.ledger_gap(entries), "", "a stored-once ledger is not a dropped ledger")

    def test_a_ledger_dropped_by_a_hand_written_entry_is_still_recovered(self):
        self.write('### User Intent\n1. "the original ask"\n\n### Current Goal\na\n')
        self.write("### Current Goal\nb\n")
        with self.ctx.open("a", encoding="utf-8") as f:          # the 2026-09-21 failure
            f.write("\n---CHECKPOINT---\n\n## Checkpoint — by hand\n\n### User Intent\nsee earlier\n")
        _, entries = cp.split_document(self.ctx.read_text(encoding="utf-8"))
        self.assertIn("the original ask", cp.ledger_gap(entries))

    def test_the_pending_buffer_is_stored_once_in_delta_mode(self):
        (self.proj / "intent.md").write_text("# I\n\n## What this is\nx\n", encoding="utf-8")
        self.write('### Intent delta\n- [2026-12-01] a standing want — source: "FIRST-WORDS"\n\n### Current Goal\na\n')
        self.write("### Current Goal\nb\n")
        self.write("### Current Goal\nc\n")
        text = self.ctx.read_text(encoding="utf-8")
        self.assertEqual(text.count("FIRST-WORDS"), 1)
        _, entries = cp.split_document(text)
        self.assertIn("FIRST-WORDS", entries[-1])

    def test_an_entry_whose_own_state_is_too_long_is_refused(self):
        p = self.write("### Current Goal\ng\n\n### Progress\n" + "detail " * 2000)
        self.assertEqual(p.returncode, 2)
        self.assertIn("NOT written", p.stderr)
        self.assertFalse(self.ctx.exists())
        long_words = '### User Intent\n1. "' + "w" * 20000 + '"\n\n### Current Goal\ng\n'
        self.assertEqual(self.write(long_words).returncode, 0, "the owner's words are not the agent's state")

    def test_read_notes_never_point_at_the_whole_file(self):
        src = (REPO / "bin/checkpoint.py").read_text(encoding="utf-8")
        for fn in ("def budget_ledger", "def budget_delta"):
            body = src[src.index(fn):src.index("\ndef ", src.index(fn) + 10)]
            self.assertNotIn("--budget 0", body)
            self.assertNotIn("full text is in the file", body)
            self.assertIn("Do not read them all", body)

    def vault_write(self, path):
        payload = json.dumps({"session_id": "s", "tool_input": {"file_path": str(path)}})
        out = subprocess.run(["bash", str(REPO / "hooks/validate-vault-write.sh")], input=payload, text=True,
                             capture_output=True, timeout=30,
                             env={"HOME": str(self.home), "PATH": "/usr/bin:/bin",
                                  "XDG_CACHE_HOME": str(self.home / "cache")}).stdout
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    FM = "---\ndate: 2026-12-09\ntags: [x]\ntype: concept\nstatus: active\n---\nsee [[other]]\n"

    def test_a_node_over_its_budget_is_told_to_split(self):
        (self.proj / "tree").mkdir()
        node = self.proj / "tree/big-node.md"
        node.write_text(self.FM + "- open item\n" * 700, encoding="utf-8")
        msg = self.vault_write(node)
        self.assertIn("OVER BUDGET", msg)
        self.assertIn("child node", msg)
        node.write_text(self.FM + "- open item\n" * 50, encoding="utf-8")
        self.assertEqual(self.vault_write(node), "")

    def test_a_note_over_800_lines_is_told_to_split(self):
        n = self.proj / "long-note.md"
        n.write_text(self.FM + "line\n" * 900, encoding="utf-8")
        self.assertIn("OVER LIMIT", self.vault_write(n))
        n.write_text(self.FM + "line\n" * 100, encoding="utf-8")
        self.assertEqual(self.vault_write(n), "")


class SaidLogTests(unittest.TestCase):
    """The log of the owner's messages: mechanical, verbatim, with what it answers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "obsidian_notes/projects/demo").mkdir(parents=True)
        self.cwd = self.home / "src/demo"
        self.cwd.mkdir(parents=True)
        (self.home / "obsidian_notes/projects/other-thing").mkdir()
        tdir = self.home / ".claude/projects/-home-x-src-demo"
        tdir.mkdir(parents=True)
        self.transcript = tdir / "sess-1234-5678.jsonl"
        self.transcript.write_text("\n".join(json.dumps(x) for x in [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Earlier answer."}]}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "SUBAGENT"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Two questions for you before I continue: 1. A or B? 2. ship?"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
        ]) + "\n", encoding="utf-8")

    def capture(self, prompt, session="sess-1234-5678"):
        payload = json.dumps({"prompt": prompt, "session_id": session, "cwd": str(self.cwd),
                              "transcript_path": str(self.transcript)})
        p = subprocess.run([sys.executable, str(REPO / "bin/said.py"), "capture"], input=payload, text=True,
                           capture_output=True, timeout=30, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual((p.returncode, p.stdout), (0, ""), "the hook must be silent: output would cost context")
        files = sorted((self.home / "obsidian_notes/projects/demo/said").glob("*.md")) \
            if (self.home / "obsidian_notes/projects/demo/said").is_dir() else []
        return files[0].read_text(encoding="utf-8") if files else ""

    def replies(self):
        files = sorted((self.home / "obsidian_notes/projects/demo/said/replies").glob("*.md"))
        return files[0].read_text(encoding="utf-8") if files else ""

    def test_a_message_is_logged_verbatim_with_what_it_answers(self):
        text = self.capture("1. B, because A was ruled out\n2. yes — ship it")
        self.assertIn("1. B, because A was ruled out\n2. yes — ship it", text)
        # The owner's file holds the owner's words only; what they answered is in replies/,
        # under the same time heading.
        self.assertNotIn("Two questions for you", text)
        answered = self.replies()
        self.assertIn("> Two questions for you before I continue: 1. A or B? 2. ship?", answered)
        self.assertNotIn("> ok", answered, "a reply to a ping is not what the owner answers")
        self.assertNotIn("SUBAGENT", answered)
        head = re.search(r"(?m)^## .*$", text).group(0)
        self.assertIn(head, answered)
        self.assertIn("session sess-123", text)
        self.assertTrue(text.startswith("---\ndate: "), "the month file must carry vault frontmatter")
        self.assertIn("project: demo", text)

    def test_the_project_is_the_one_the_session_started_in_not_where_the_agent_cd_ed(self):
        self.cwd = self.home / "obsidian_notes/projects/other-thing"      # the agent wandered off
        self.assertIn("filed where the session began", self.capture("filed where the session began"))
        self.assertFalse((self.home / "obsidian_notes/projects/other-thing/said").exists())

    def test_a_message_resent_after_an_interrupt_is_logged_once(self):
        self.capture("same opening words, first try")
        import time
        time.sleep(1.1)
        text = self.capture("same opening words, first try\nand a line added before sending again")
        self.assertEqual(text.count("same opening words"), 1, "the later version replaces the earlier")
        self.assertIn("a line added before sending again", text)
        self.assertEqual(self.replies().count("\n## 20"), 1, "and so does what it answered")
        time.sleep(1.1)
        self.assertEqual(self.capture("a different message").count("## 20"), 2)

    def test_an_early_edit_is_still_a_resend_but_a_follow_up_is_kept(self):
        """Measured on 688 owner messages: 46 of 47 back-to-back messages were edits of the
        one before, some changed within the first 20 characters; the one real follow-up
        opened differently. Losing a message is the failure to avoid, a duplicate is not."""
        import time
        self.capture("yes, i like the first one. let's go with this")
        time.sleep(1.1)
        text = self.capture("yes, i like the recommended one. let's go with this and also add a test")
        self.assertEqual(text.count("## 20"), 1)
        self.assertIn("the recommended one", text)
        self.assertNotIn("the first one", text)
        time.sleep(1.1)
        text = self.capture("Also 4, yes; you can merge and push whenever")
        self.assertEqual(text.count("## 20"), 2, "a follow-up that opens differently is a second message")
        with self.transcript.open("a", encoding="utf-8") as f:    # the assistant answers in between
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Merged and pushed; anything else on item 4?"}]}}) + "\n")
        time.sleep(1.1)
        text = self.capture("Also 4, yes; you can merge and push whenever")
        self.assertEqual(text.count("## 20"), 3, "the same words after a new reply are a new message")

    def test_scheduled_prompts_and_injected_blocks_are_not_the_owner(self):
        for p in ('[cache keep-alive] Reply with the single word "ok".', "[check-in] State at 02:20",
                  "<task-notification>done</task-notification>", "/compact", "   "):
            self.assertEqual(self.capture(p), "", p)

    def test_the_hook_is_bound_for_claude(self):
        hooks = json.loads((REPO / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertIn("said.py capture", hooks["UserPromptSubmit"][0]["hooks"][0]["command"])

    def test_a_long_answered_message_is_kept_whole(self):
        """Measured 2026-12-09: 29% of the answered messages were longer than the excerpt
        first stored, and lost a median 36% from their middle: the part being answered."""
        long = "HEAD " + "x" * 9000 + " MIDDLE-POINT-3 " + "y" * 9000 + " the decisions for you: 1. TAIL"
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": long}]}}) + "\n")
        self.capture("3. agreed")
        answered = self.replies()
        for part in ("HEAD", "MIDDLE-POINT-3", "1. TAIL"):
            self.assertIn(part, answered)
        self.assertNotIn("[…]", answered)


class HookClampTests(unittest.TestCase):
    def test_a_part_that_overruns_anyway_is_cut_at_a_line_end(self):
        """The pending-dispositions block is not budgeted line by line; the clamp must hold it."""
        with tempfile.TemporaryDirectory() as home:
            fake = Path(home) / ".agent-configs/bin"
            fake.mkdir(parents=True)
            (fake / "instincts.py").write_text("print('\\n'.join('READY ' + 'q' * 200 for _ in range(200)))\n")
            out = subprocess.run(["bash", str(REPO / "hooks/session-start.sh"), "global"], input="{}", text=True,
                                 capture_output=True, cwd=home, timeout=30,
                                 env={"HOME": home, "PATH": "/usr/bin:/bin"}).stdout
            self.assertLess(len(out), 10_000)
            self.assertIn("… output cut at", out.splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
