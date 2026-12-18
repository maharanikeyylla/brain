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
        # The receipt names the exact page version this run committed.
        self.assertEqual(
            out["page_sha256"],
            hashlib.sha256(self.page.read_bytes()).hexdigest())
        # The page states who vouches for the figures: not the hash gate.
        self.assertIn("do not by themselves prove the figures", page)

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

    def test_empty_files_list_exits_2_and_writes_no_page(self):
        self.write_summary(summary(files=[]))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("files", json.loads(result.stdout)["missing"])
        self.assertFalse(self.page.exists())

    def test_duplicate_files_exit_2_and_write_no_page(self):
        self.write_summary(summary(files=["planned.csv", "planned.csv"]))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("files", json.loads(result.stdout)["missing"])
        self.assertFalse(self.page.exists())

    def test_non_utf8_manifest_exits_3_and_writes_no_page(self):
        (self.folder / "files.sha256").write_bytes(b"\xff\xfe not utf-8\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(self.page.exists())

    def test_manifest_directory_exits_3_and_writes_no_page(self):
        (self.folder / "dir.sha256").mkdir()
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("dir.sha256", json.loads(result.stdout)["mismatch"][0])
        self.assertFalse(self.page.exists())

    def test_conflicting_manifest_hashes_exit_3(self):
        digest = hashlib.sha256(
            (self.folder / "planned.csv").read_bytes()).hexdigest()
        # A second manifest agreeing with the first still renders.
        (self.folder / "more.sha256").write_text(f"{digest}  planned.csv\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # A conflicting hash for the same file is a mismatch, whichever
        # manifest sorts last.
        wrong = "0" * 64
        (self.folder / "more.sha256").write_text(f"{wrong}  planned.csv\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3)
        self.assertIn("planned.csv", json.loads(result.stdout)["mismatch"])

    def test_asterisk_and_leading_space_filenames_verify(self):
        (self.folder / "*star.txt").write_text("star\n")
        (self.folder / " lead.txt").write_text("lead\n")
        names = ["planned.csv", "*star.txt", " lead.txt"]
        lines = []
        for name in names:
            digest = hashlib.sha256((self.folder / name).read_bytes()).hexdigest()
            # planned.csv in binary-marker form, the rest in text form.
            marker = "*" if name == "planned.csv" else " "
            lines.append(f"{digest} {marker}{name}")
        (self.folder / "files.sha256").write_text("\n".join(lines) + "\n")
        self.write_summary(summary(files=names))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["files_checked"], 3)

    @unittest.skipIf(os.geteuid() == 0, "root reads through chmod 000")
    def test_unreadable_listed_file_exits_3(self):
        target = self.folder / "notes.txt"
        target.chmod(0o000)
        try:
            result = self.run_tool("eia-audit")
        finally:
            target.chmod(0o644)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("notes.txt", json.loads(result.stdout)["mismatch"])
        self.assertFalse(self.page.exists())

    def test_default_work_root_resolves_from_box_tool_folder(self):
        # bin/box runs tools with cwd state/box/tools/<name>/ and no
        # AUDIT_PAGE_WORK_ROOT; the default must reach state/home/work/.
        state = self.root / "state"
        tool_cwd = state / "box" / "tools" / "audit-page"
        tool_cwd.mkdir(parents=True)
        folder = state / "home" / "work" / "eia-audit"
        folder.mkdir(parents=True)
        (folder / "planned.csv").write_text("id,status\n1,planned\n")
        (folder / "notes.txt").write_text("counts\n")
        lines = []
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(summary()))
        env = {k: v for k, v in os.environ.items()
               if k != "AUDIT_PAGE_WORK_ROOT"}
        result = subprocess.run(
            [sys.executable, str(TOOL), "eia-audit"],
            capture_output=True, text=True, env=env, cwd=tool_cwd)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(
            (state / "home" / "work" / "audit-page" / "eia-audit.md").is_file())

    def test_unwritable_page_exits_4_and_leaves_no_partial_page(self):
        blocker = self.root / "audit-page"
        blocker.write_text("a file where the page directory must go")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 4)
        self.assertEqual(blocker.read_text(),
                         "a file where the page directory must go")

    def test_a_symlinked_folder_outside_the_root_exits_2(self):
        # The folder name is plain, but the folder
        # itself is a symlink out of the work root:
        # confinement resolves it and refuses.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outside.rmdir())
        (self.root / "linked-audit").symlink_to(outside, target_is_directory=True)
        result = self.run_tool("linked-audit")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"error": "bad folder"})

    def test_a_symlinked_listed_file_outside_the_folder_exits_3(self):
        # The listed name is plain, but the file
        # behind it links outside the audit folder:
        # the gate vouches only for files the folder
        # holds, so the outside target is a mismatch
        # even though its bytes hash to the manifest.
        outside = self.root / "outside-notes.txt"
        outside.write_text("counts\n")
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to(outside)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3)
        self.assertIn("notes.txt", json.loads(result.stdout)["mismatch"])
        self.assertFalse(self.page.exists())

    def test_a_symlink_staying_inside_the_folder_still_verifies(self):
        (self.folder / "real-notes.txt").write_text("counts\n")
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to("real-notes.txt")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.page.is_file())

    def test_a_lone_surrogate_title_exits_2_and_writes_nothing(self):
        # JSON accepts "\ud800" as a string, but it
        # cannot be encoded as UTF-8: validation
        # rejects it with structured JSON instead of
        # dying at the page write, and no page or
        # temp file is left behind.
        (self.folder / "summary.json").write_text(
            json.dumps(summary()).replace(
                "ERCO planned generators, September to October",
                "broken \\ud800 title"))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("title", json.loads(result.stdout)["missing"])
        self.assertFalse(self.page.exists())
        self.assertEqual(list((self.root / "audit-page").glob("*.tmp"))
                         if (self.root / "audit-page").exists() else [], [])

    def test_a_self_referential_listed_file_exits_3(self):
        # A listed name that links to itself makes
        # resolve() raise instead of returning a
        # path: the gate cannot vouch for it, so it
        # is a mismatch (exit 3), not a traceback.
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to("notes.txt")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("notes.txt", json.loads(result.stdout)["mismatch"])
        self.assertFalse(self.page.exists())

    def test_a_self_referential_folder_exits_2(self):
        # The folder itself links to itself, so
        # resolving it raises: a bad folder (exit 2)
        # with structured JSON, not a traceback.
        (self.root / "loop-audit").symlink_to("loop-audit")
        result = self.run_tool("loop-audit")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"error": "bad folder"})

    def test_a_symlinked_output_folder_outside_the_root_exits_4(self):
        # The page folder is a symlink out of the
        # work root: the write resolves it after
        # creating it and refuses (exit 4) instead
        # of publishing through the outside target.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outside.rmdir())
        (self.root / "audit-page").symlink_to(outside, target_is_directory=True)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("cannot write page", json.loads(result.stdout)["error"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_valid_unicode_title_renders(self):
        self.write_summary(summary(title="Générateurs ERCO — résumé ☀"))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Générateurs ERCO — résumé ☀",
                      self.page.read_text(encoding="utf-8"))



    def test_receipt_names_the_effective_page_path(self):
        # With a custom work root the receipt must
        # name the page this run actually wrote,
        # not the default state/home/work location.
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["page"], str(self.page.resolve()))
        self.assertTrue(Path(out["page"]).is_file())

    def test_output_folder_swap_mid_write_cannot_redirect_page(self):
        # The write binds the output folder to a
        # descriptor before creating the page, so
        # swapping the folder pathname for a symlink
        # mid-write cannot move the page outside the
        # work root: the page lands in the folder
        # that was checked, and the symlink target
        # stays empty. Against pathname-based writes
        # this swap redirects the page outside.
        import contextlib
        import importlib.util
        import io
        from unittest import mock
        spec = importlib.util.spec_from_file_location("audit_page_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outside.rmdir())
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-checked"
        real_replace = os.replace
        swapped = []

        def swapping_replace(src, dst, **kwargs):
            if not swapped:
                swapped.append(True)
                out_dir.rename(moved)
                out_dir.symlink_to(outside, target_is_directory=True)
            return real_replace(src, dst, **kwargs)

        with mock.patch.dict(os.environ, {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "replace", swapping_replace), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((moved / "eia-audit.md").is_file())
        # The receipt names the page that was actually
        # written — under the folder's new pathname, not
        # through the symlink now standing at the old one —
        # and its hash is that page's hash.
        out = json.loads(buf.getvalue())
        self.assertEqual(out["page"], str((moved / "eia-audit.md").resolve()))
        self.assertEqual(
            out["page_sha256"],
            hashlib.sha256(Path(out["page"]).read_bytes()).hexdigest())

    def test_output_folder_swap_before_open_cannot_redirect_page(self):
        # The page folder is opened by walking from a
        # descriptor on the work root, never by pathname,
        # so swapping an intermediate component — the
        # root itself — for a symlink before the folder
        # is opened cannot redirect the page: it lands
        # in the checked root under its new pathname,
        # and the symlink target stays empty. A pathname
        # open follows the swapped root out and writes
        # there, because O_NOFOLLOW guards only the last
        # component.
        import contextlib
        import importlib.util
        import io
        import shutil
        from unittest import mock
        spec = importlib.util.spec_from_file_location("audit_page_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        outside = Path(tempfile.mkdtemp())
        (outside / "audit-page").mkdir()
        moved_root = self.root.parent / (self.root.name + "-moved")
        real_mkdir = os.mkdir
        swapped = []

        def swapping_mkdir(path, mode=0o777, *, dir_fd=None):
            result = real_mkdir(path, mode, dir_fd=dir_fd)
            if not swapped:
                swapped.append(True)
                self.root.rename(moved_root)
                self.root.symlink_to(outside, target_is_directory=True)
            return result

        try:
            with mock.patch.dict(os.environ, {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                    mock.patch.object(os, "mkdir", swapping_mkdir), \
                    contextlib.redirect_stdout(io.StringIO()) as buf:
                code = module.main(["run.py", "eia-audit"])
            outside_files = list((outside / "audit-page").iterdir())
            written = moved_root / "audit-page" / "eia-audit.md"
            receipt = json.loads(buf.getvalue())
            receipt_page = receipt.get("page")
            expected_page = str(written.resolve())
            digest_ok = written.is_file() and \
                hashlib.sha256(written.read_bytes()).hexdigest() == \
                receipt.get("page_sha256")
        finally:
            if self.root.is_symlink():
                self.root.unlink()
            if moved_root.exists():
                moved_root.rename(self.root)
            shutil.rmtree(outside, ignore_errors=True)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(outside_files, [])
        self.assertEqual(receipt_page, expected_page)
        self.assertTrue(digest_ok)

    def test_long_folder_name_renders_page(self):
        # A folder name near the 255-byte component
        # limit still renders: the page name fits, and
        # the temp name no longer borrows the folder
        # name, so it fits too. A temp name built from
        # the folder name overflows the limit and the
        # write fails with exit 4.
        long_name = "a" * 250
        folder = self.root / long_name
        folder.mkdir()
        (folder / "planned.csv").write_text("id,status\n1,planned\n")
        (folder / "notes.txt").write_text("counts\n")
        lines = []
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(summary()))
        result = self.run_tool(long_name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        page = self.root / "audit-page" / f"{long_name}.md"
        self.assertTrue(page.is_file())
        self.assertEqual(json.loads(result.stdout)["page"],
                         str(page.resolve()))

if __name__ == "__main__":
    unittest.main()
