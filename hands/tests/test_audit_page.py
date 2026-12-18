"""Tests for home/tools/audit-page/run.py (issue #3609)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "home" / "tools" / "audit-page" / "run.py"


def summary(**over):
    data = {
        "title": "ERCO planned generators, September to October",
        "region": "ERCO",
        "editions": ["September EIA-860M", "October EIA-860M"],
        "planned_total": 516,
        "withdrawn_or_vanished": 10,
        "added": 9,
        "method": "Compared the planned-generator tables of the two editions.",
        "files": ["planned.csv", "notes.txt"],
    }
    data.update(over)
    return data


class AuditPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.folder = self.root / "eia-audit"
        self.folder.mkdir()
        (self.folder / "planned.csv").write_text("id,status\n1,planned\n")
        (self.folder / "notes.txt").write_text("counts\n")
        self.write_manifest()
        self.write_summary(summary())

    def tearDown(self):
        self.tmp.cleanup()

    def write_summary(self, data):
        (self.folder / "summary.json").write_text(json.dumps(data))

    def write_manifest(self):
        lines = []
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256((self.folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text("\n".join(lines) + "\n")

    def run_tool(self, *args, root=None):
        env = dict(os.environ, AUDIT_PAGE_WORK_ROOT=str(root or self.root))
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, env=env)

    @property
    def page(self):
        return self.root / "audit-page" / "eia-audit.md"

    def test_matching_hashes_render_page_with_share(self):
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["share_pct"], "1.94")
        self.assertEqual(out["files_checked"], 2)
        page = self.page.read_text()
        self.assertIn("1.94%", page)
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256((self.folder / name).read_bytes()).hexdigest()
            self.assertIn(name, page)
            self.assertIn(digest, page)

    def test_one_changed_byte_exits_3_and_writes_no_page(self):
        (self.folder / "notes.txt").write_text("countz\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3)
        self.assertIn("notes.txt", json.loads(result.stdout)["mismatch"])
        self.assertFalse(self.page.exists())

    def test_missing_listed_file_exits_3(self):
        (self.folder / "notes.txt").unlink()
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3)
        self.assertFalse(self.page.exists())

    def test_no_manifest_exits_3(self):
        (self.folder / "files.sha256").unlink()
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["mismatch"], ["<no manifest>"])

    def test_bad_folder_arguments_exit_2(self):
        for args in [(), ("a/b",), ("..",), ("../eia-audit",), ("",)]:
            result = self.run_tool(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(json.loads(result.stdout), {"error": "bad folder"})

    def test_missing_field_and_non_integer_count_exit_2(self):
        data = summary()
        del data["method"]
        self.write_summary(data)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("method", json.loads(result.stdout)["missing"])
        self.write_summary(summary(planned_total="516"))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("planned_total", json.loads(result.stdout)["missing"])
        self.write_summary(summary(added=True))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("added", json.loads(result.stdout)["missing"])

    def test_missing_summary_exits_2(self):
        (self.folder / "summary.json").unlink()
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("title", json.loads(result.stdout)["missing"])

    def test_impossible_counts_exit_2(self):
        for over in ({"planned_total": 0},
                     {"withdrawn_or_vanished": 517},
                     {"withdrawn_or_vanished": -1}):
            self.write_summary(summary(**over))
            result = self.run_tool("eia-audit")
            self.assertEqual(result.returncode, 2, over)
            self.assertEqual(json.loads(result.stdout), {"error": "counts"})

    def test_unwritable_page_exits_4_and_leaves_no_partial_page(self):
        blocker = self.root / "audit-page"
        blocker.write_text("a file where the page directory must go")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 4)
        self.assertEqual(blocker.read_text(),
                         "a file where the page directory must go")


if __name__ == "__main__":
    unittest.main()
