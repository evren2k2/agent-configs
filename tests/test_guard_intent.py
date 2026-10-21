"""hooks/guard-intent.sh — projects/<p>/intent.md is append-only for agents."""
from __future__ import annotations
import json, os, subprocess, tempfile, unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "guard-intent.sh"


def run(payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(HOOK)], input=json.dumps(payload), text=True, capture_output=True)


class GuardIntentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name) / "obsidian_notes" / "projects" / "demo"
        self.proj.mkdir(parents=True)
        self.note = self.proj / "intent.md"
        self.note.write_text("---\ntype: intent\n---\n## Decided\n- i1 [2026-10-20] I want A.\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_that_appends_passes(self):
        cur = self.note.read_text(encoding="utf-8")
        r = run({"tool_name": "Write", "tool_input": {"file_path": str(self.note), "content": cur + "- i2 [2026-10-21] I want B.\n"}})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_write_that_rewrites_is_refused(self):
        r = run({"tool_name": "Write", "tool_input": {"file_path": str(self.note), "content": "---\ntype: intent\n---\n## Decided\n- i1 I want A, reworded.\n"}})
        self.assertEqual(r.returncode, 2)
        self.assertIn("APPEND-ONLY", r.stderr)

    def test_creating_the_note_is_allowed(self):
        new = self.proj.parent / "other" / "intent.md"
        r = run({"tool_name": "Write", "tool_input": {"file_path": str(new), "content": "x"}})
        self.assertEqual(r.returncode, 0)

    def test_edit_append_passes_and_edit_change_is_refused(self):
        last = "- i1 [2026-10-20] I want A."
        ok = run({"tool_name": "Edit", "tool_input": {"file_path": str(self.note), "old_string": last, "new_string": last + "\n- i2 I want B."}})
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = run({"tool_name": "Edit", "tool_input": {"file_path": str(self.note), "old_string": last, "new_string": "- i1 I want A and B."}})
        self.assertEqual(bad.returncode, 2)

    def test_bash_rewrite_is_refused_and_append_passes(self):
        bad = run({"tool_name": "Bash", "tool_input": {"command": f"sed -i 's/A/B/' {self.note}"}})
        self.assertEqual(bad.returncode, 2)
        trunc = run({"tool_name": "Bash", "tool_input": {"command": f"echo x > {self.note}"}})
        self.assertEqual(trunc.returncode, 2)
        ok = run({"tool_name": "Bash", "tool_input": {"command": f"cat >> {self.note} <<'EOF'\n- i2 I want B.\nEOF"}})
        self.assertEqual(ok.returncode, 0, ok.stderr)
        read = run({"tool_name": "Bash", "tool_input": {"command": f"grep -n Decided {self.note}"}})
        self.assertEqual(read.returncode, 0)
        prose = run({"tool_name": "Bash", "tool_input": {"command": "cat > README.md <<'EOF'\nsee `projects/<p>/intent.md` and intent.md\nEOF"}})
        self.assertEqual(prose.returncode, 0, prose.stderr)
        nospace = run({"tool_name": "Bash", "tool_input": {"command": f"echo x >{self.note}"}})
        self.assertEqual(nospace.returncode, 2)

    def test_other_files_are_ignored(self):
        r = run({"tool_name": "Write", "tool_input": {"file_path": str(self.proj / "working-context.md"), "content": "anything"}})
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
