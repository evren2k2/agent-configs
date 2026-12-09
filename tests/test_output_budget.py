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
