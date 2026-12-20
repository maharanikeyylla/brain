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
        # CR24: isolate the record key's config
        # home for every test, separate from the
        # work root: an ordinary publish creates
        # record.key under XDG_CONFIG_HOME, and
        # reaching the caller's real ~/.config
        # would persist a key across runs and
        # couple test outcomes to its state.
        from unittest import mock
        self.config = tempfile.TemporaryDirectory()
        self.addCleanup(self.config.cleanup)
        xdg_patch = mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": self.config.name})
        xdg_patch.start()
        self.addCleanup(xdg_patch.stop)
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
        # at the commit cannot move the page outside
        # the work root: the page lands in the folder
        # that was checked, and the symlink target
        # stays empty. Against pathname-based writes
        # this swap redirects the page outside.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outside.rmdir())
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-checked"
        real_link = os.link
        swapped = []

        def swapping_link(src, dst, **kwargs):
            if not swapped and str(dst) == "eia-audit.md":
                swapped.append(True)
                out_dir.rename(moved)
                out_dir.symlink_to(outside, target_is_directory=True)
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ, {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", swapping_link), \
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

    def _load_module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("audit_page_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def plant_registry(self, out, tag, names):
        # Record scratch the way this tool does: full
        # entry identity under the authenticated
        # registry, so the sweep may act on it.
        module = self._load_module()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            for name in names:
                module._registry_add(
                    dir_fd, tag, name,
                    module._entry_id(
                        os.stat(name, dir_fd=dir_fd,
                                follow_symlinks=False)))
        finally:
            os.close(dir_fd)


    def test_swapped_temp_cannot_substitute_the_published_page(self):
        # The staged temp entry is replaced by another
        # file just before the commit: the commit
        # publishes the staged descriptor, never the
        # temp name, so the substituted bytes cannot
        # become the page and the genuine page is
        # published with its receipt.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        swapped = []

        def swapping_link(src, dst, **kwargs):
            if not swapped and str(dst) == "eia-audit.md":
                swapped.append(True)
                dir_fd = kwargs["dst_dir_fd"]
                for name in os.listdir(dir_fd):
                    if name.startswith(".tmp-"):
                        os.unlink(name, dir_fd=dir_fd)
                        fd = os.open(name, os.O_CREAT | os.O_WRONLY,
                                     0o600, dir_fd=dir_fd)
                        os.write(fd, b"someone else's page\n")
                        os.close(fd)
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", swapping_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        out = json.loads(buf.getvalue())
        self.assertEqual(
            out["page_sha256"],
            hashlib.sha256(self.page.read_bytes()).hexdigest())
        self.assertNotIn("someone else's page", self.page.read_text())


    def test_swapped_temp_cannot_replace_the_previous_page_with_foreign_bytes(self):
        # Same substitution with a page from an earlier
        # run at the destination: the previous page is
        # replaced only by the genuine staged page,
        # never by the substituted bytes.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link = os.link
        swapped = []

        def swapping_link(src, dst, **kwargs):
            # A rerun links the staged descriptor to a
            # .trash- publish name and exchanges it
            # with the page: the substitution hook
            # must fire on that link, not on a link
            # to the canonical name this path never
            # makes.
            if not swapped and str(dst).startswith(".trash-"):
                swapped.append(True)
                dir_fd = kwargs["dst_dir_fd"]
                for name in os.listdir(dir_fd):
                    if name.startswith(".tmp-"):
                        os.unlink(name, dir_fd=dir_fd)
                        fd = os.open(name, os.O_CREAT | os.O_WRONLY,
                                     0o600, dir_fd=dir_fd)
                        os.write(fd, b"someone else's page\n")
                        os.close(fd)
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", swapping_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(swapped)
        self.assertEqual(code, 0, buf.getvalue())
        page = self.page.read_text()
        self.assertNotIn("someone else's page", page)
        self.assertNotEqual(page, "previous page\n")
        self.assertIn("ERCO planned generators", page)


    def _tamper_backup_and_fail_receipt(self, backup_action):
        # Run the tool with a previous page in place
        # while another writer interferes with the
        # rollback backup entry at the commit
        # (backup_action: "remove" or "substitute")
        # and corrupts the published page in place,
        # so verification fails and forces a
        # rollback. Returns (exit code, captured
        # stdout, output folder).
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link = os.link
        real_readlink = os.readlink
        tampered = []

        real_exchange = module._rename_exchange

        def tampering_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not tampered:
                tampered.append(True)
                for name in os.listdir(dir_fd):
                    if name.startswith(".bak-"):
                        os.unlink(name, dir_fd=dir_fd)
                        if backup_action == "substitute":
                            fd = os.open(
                                name, os.O_CREAT | os.O_WRONLY,
                                0o600, dir_fd=dir_fd)
                            os.write(fd, b"planted backup\n")
                            os.close(fd)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        return code, buf.getvalue(), out_dir


    def test_backup_name_removed_still_restores_the_previous_page(self):
        # The backup entry is deleted at the commit,
        # before the rollback runs: the recovery
        # descriptor bound before the commit still
        # holds the previous page, so the failed run
        # restores it instead of leaving no page.
        code, out, moved = self._tamper_backup_and_fail_receipt("remove")
        self.assertEqual(code, 4, out)
        self.assertNotIn("share_pct", out)
        self.assertEqual((moved / "eia-audit.md").read_text(),
                         "previous page\n")


    def test_substituted_backup_name_is_never_restored(self):
        # The backup entry is replaced by a different
        # file at the commit: the rollback restores
        # from the descriptor bound before the commit,
        # so the previous page comes back and the
        # planted bytes are never published.
        code, out, moved = self._tamper_backup_and_fail_receipt("substitute")
        self.assertEqual(code, 4, out)
        self.assertNotIn("share_pct", out)
        self.assertEqual((moved / "eia-audit.md").read_text(),
                         "previous page\n")


    def test_backup_swapped_during_rollback_is_never_restored(self):
        # The backup entry is swapped for planted bytes
        # after the rollback has captured the failed
        # page but before the restore publishes: the
        # restore uses the descriptor bound before the
        # commit, so the previous page comes back and
        # the planted bytes are never published.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link = os.link
        real_replace = os.replace
        real_readlink = os.readlink
        renamed = []
        swapped_backup = []

        real_exchange = module._rename_exchange

        def tampering_exchange(dir_fd, name_a, name_b):
            # Corrupt the published page in place
            # after the commit exchange so
            # verification fails and the rollback
            # runs.
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not renamed:
                renamed.append(True)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        trash_replaces = []

        def swapping_replace(src, dst, **kwargs):
            dir_fd = kwargs.get("src_dir_fd")
            if dir_fd is not None and str(dst).startswith(".trash-"):
                trash_replaces.append(True)
            # The commit publishes by atomic exchange,
            # so the first .trash- rename is the
            # rollback's capture. Swap the backup
            # there, so the swap lands in the phase
            # this test is about.
            if dir_fd is not None and not swapped_backup and \
                    len(trash_replaces) == 1:
                swapped_backup.append(True)
                for name in os.listdir(dir_fd):
                    if name.startswith(".bak-"):
                        os.unlink(name, dir_fd=dir_fd)
                        fd = os.open(name, os.O_CREAT | os.O_WRONLY,
                                     0o600, dir_fd=dir_fd)
                        os.write(fd, b"planted backup\n")
                        os.close(fd)
            return real_replace(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                mock.patch.object(os, "replace", swapping_replace), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(swapped_backup)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual((out_dir / "eia-audit.md").read_text(),
                         "previous page\n")

    def test_foreign_update_after_publish_is_left_untouched(self):
        # Another writer installs a legitimate update
        # after this run's replace but before its
        # verification reads the page: the failed run
        # no longer owns the destination, so the
        # rollback leaves the update in place instead
        # of overwriting or deleting it, and keeps the
        # previous page under its backup name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_open = os.open
        real_link = os.link
        swapped = []
        committed = []

        real_exchange = module._rename_exchange

        def committing_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result:
                committed.append(True)
            return result

        def swapping_open(path, flags, mode=0o777, *, dir_fd=None):
            # Swap only at the verification open: the
            # commit has landed and the open carries
            # O_NONBLOCK. Earlier opens of the same
            # name bind the previous page for the
            # backup and the capture.
            if str(path) == "eia-audit.md" and dir_fd is not None \
                    and committed and flags & os.O_NONBLOCK \
                    and not swapped:
                swapped.append(True)
                os.unlink(path, dir_fd=dir_fd)
                fd = real_open(path, os.O_CREAT | os.O_WRONLY, 0o600,
                               dir_fd=dir_fd)
                os.write(fd, b"legitimate update\n")
                os.close(fd)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  committing_exchange), \
                mock.patch.object(os, "open", swapping_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(committed)
        self.assertTrue(swapped)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertIn("previous page is kept as", buf.getvalue())
        self.assertEqual(self.page.read_text(), "legitimate update\n")
        backups = [n for n in os.listdir(self.root / "audit-page")
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual(
                (self.root / "audit-page" / backup).read_text(),
                "previous page\n")


    def test_competing_update_at_commit_remains_in_place(self):
        # Another writer installs a newer page in the
        # same instant this run commits, before any
        # ownership check could observe the staged
        # page: ownership comes from the staged
        # identity bound at the commit, so the newer
        # page is foreign and remains, and the
        # previous page is kept under its backup name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link = os.link
        real_replace = os.replace
        installed = []

        def install_competitor(dir_fd):
            os.unlink("eia-audit.md", dir_fd=dir_fd)
            fd = os.open("eia-audit.md", os.O_CREAT | os.O_WRONLY,
                         0o600, dir_fd=dir_fd)
            os.write(fd, b"competing update\n")
            os.close(fd)

        real_exchange = module._rename_exchange

        def committing_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not installed:
                installed.append(True)
                install_competitor(dir_fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  committing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual(self.page.read_text(), "competing update\n")
        backups = [n for n in os.listdir(self.root / "audit-page")
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual(
                (self.root / "audit-page" / backup).read_text(),
                "previous page\n")

    def test_foreign_directory_at_destination_is_never_moved(self):
        # Another writer replaces the destination with
        # a directory right after the commit: rollback
        # establishes ownership before moving anything,
        # so the directory stays at the destination
        # name instead of being renamed away and
        # stranded under a scratch name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link = os.link
        real_replace = os.replace
        installed = []

        def install_directory(dir_fd):
            os.unlink("eia-audit.md", dir_fd=dir_fd)
            os.mkdir("eia-audit.md", dir_fd=dir_fd)

        real_exchange = module._rename_exchange

        def committing_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not installed:
                installed.append(True)
                install_directory(dir_fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  committing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertTrue(self.page.is_dir())
        backups = [n for n in os.listdir(self.root / "audit-page")
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual(
                (self.root / "audit-page" / backup).read_text(),
                "previous page\n")

    @unittest.skipIf(os.geteuid() == 0, "root reads through chmod")
    def test_write_only_previous_page_refuses_publication(self):
        # A previous page with mode 0200 can be
        # hard-linked but not read back: publication
        # binds a usable recovery handle before
        # committing, so it refuses (exit 4) and the
        # previous page stays untouched at the
        # destination instead of being replaced with
        # no way back.
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        os.chmod(self.page, 0o200)
        try:
            result = self.run_tool("eia-audit")
        finally:
            os.chmod(self.page, 0o600)
        self.assertEqual(result.returncode, 4,
                         result.stdout + result.stderr)
        self.assertEqual(self.page.read_text(), "previous page\n")
        self.assertEqual(
            [n for n in os.listdir(self.root / "audit-page")
             if n.startswith(".bak-")], [])

    def test_scratch_named_evidence_and_operator_backup_survive(self):
        # The input folder is the output folder and
        # lists an evidence file whose name matches
        # the old scratch pattern, next to a backup
        # kept for the operator and another page's
        # scratch: cleanup is scoped to this page's
        # own transaction, so all three survive and
        # only this page's abandoned scratch is
        # removed.
        folder = self.root / "audit-page"
        folder.mkdir()
        evidence = folder / ".tmp-evidence.tmp"
        evidence.write_text("evidence\n")
        (folder / "notes.txt").write_text("counts\n")
        lines = []
        for name in (".tmp-evidence.tmp", "notes.txt"):
            digest = hashlib.sha256(
                (folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(
            summary(files=[".tmp-evidence.tmp", "notes.txt"])))
        (folder / ".bak-operator.tmp").write_text("kept\n")
        (folder / ".tmp-otherscratch.tmp").write_text("other\n")
        tag = hashlib.sha256(b"audit-page.md").hexdigest()
        abandoned = folder / f".tmp-{tag}-0123456789ab.tmp"
        abandoned.write_text("own\n")
        self.plant_registry(folder, tag, [abandoned.name])
        result = self.run_tool("audit-page")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(evidence.read_text(), "evidence\n")
        self.assertEqual((folder / ".bak-operator.tmp").read_text(),
                         "kept\n")
        self.assertEqual(
            (folder / ".tmp-otherscratch.tmp").read_text(), "other\n")
        self.assertFalse(abandoned.exists())
        self.assertTrue((folder / "audit-page.md").is_file())

    def test_copy_fallback_never_installs_a_substituted_copy(self):
        # The receipt fails and the backup descriptor
        # link fails, so rollback restores through a
        # copy — but another writer substitutes the
        # copy entry just before it is published:
        # publication is bound to the copy descriptor,
        # whose inode the substitution unlinked, so
        # the restore fails closed: the planted bytes
        # never reach the destination and the
        # previous page stays under its backup name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link_fd = module._link_fd_into
        real_replace = os.replace
        real_readlink = os.readlink
        page_calls = []
        renamed = []
        substituted = []

        real_exchange = module._rename_exchange

        def tampering_exchange(dir_fd, name_a, name_b):
            # Corrupt the published page in place
            # after the commit exchange: verification
            # hashes the published entry, fails, and
            # the rollback runs with the staged entry
            # still at the destination.
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not renamed:
                renamed.append(True)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        def substituting_link_fd(fd, page_name, dir_fd,
                                 expected_id):
            if page_name != "eia-audit.md":
                return real_link_fd(fd, page_name, dir_fd,
                                    expected_id)
            # The commit publishes by atomic exchange,
            # so the first page-name link is the
            # rollback's backup link and the second is
            # the copy's publication.
            page_calls.append(True)
            if len(page_calls) == 1:
                return False
            substituted.append(True)
            for name in os.listdir(dir_fd):
                if not name.startswith(".tmp-"):
                    continue
                st = os.stat(name, dir_fd=dir_fd,
                             follow_symlinks=False)
                if (st.st_dev, st.st_ino) == expected_id:
                    os.unlink(name, dir_fd=dir_fd)
                    cfd = os.open(name,
                                  os.O_CREAT | os.O_WRONLY,
                                  0o600, dir_fd=dir_fd)
                    os.write(cfd, b"planted copy\n")
                    os.close(cfd)
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  substituting_link_fd), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(len(page_calls), 2)
        self.assertTrue(substituted)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertIn("could not be restored", buf.getvalue())
        self.assertFalse((out_dir / "eia-audit.md").exists())
        backups = [n for n in os.listdir(out_dir)
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual((out_dir / backup).read_text(),
                             "previous page\n")
        planted = [(out_dir / n).read_text()
                   for n in os.listdir(out_dir)
                   if n.startswith(".tmp-")]
        self.assertIn("planted copy\n", planted)
    def test_tagged_foreign_scratch_and_retained_trash_survive(self):
        # The sweep proves ownership from the scratch
        # registry, never from the per-page tag alone:
        # a foreign file carrying this page's tag, an
        # unregistered file in the exact scratch shape,
        # and a sole-name .trash- entry a rollback may
        # have retained all survive, while a .trash-
        # entry whose inode survives under another name
        # is reconciled.
        (self.root / "audit-page").mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        out = self.root / "audit-page"
        (out / f".tmp-{tag}-notes.tmp").write_text("foreign\n")
        (out / f".tmp-{tag}-abcdef012345.tmp").write_text("planted\n")
        (out / f".trash-{tag}-0123456789ab.tmp").write_text("kept\n")
        shared = out / f".trash-{tag}-fedcba987654.tmp"
        shared.write_text("previous\n")
        os.link(shared, out / f".bak-{tag}-0123456789ab.tmp")
        # The shared entry is reconciled only with
        # registry proof of ownership at its
        # recorded identity.
        self.plant_registry(out, tag, [shared.name])
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual((out / f".tmp-{tag}-notes.tmp").read_text(),
                         "foreign\n")
        self.assertEqual(
            (out / f".tmp-{tag}-abcdef012345.tmp").read_text(),
            "planted\n")
        self.assertEqual(
            (out / f".trash-{tag}-0123456789ab.tmp").read_text(),
            "kept\n")
        self.assertFalse(shared.exists())
        self.assertEqual(
            (out / f".bak-{tag}-0123456789ab.tmp").read_text(),
            "previous\n")

    def test_lock_failure_refuses_publication(self):
        # A lock that cannot be taken fails closed:
        # the run refuses to publish unlocked, exits
        # 4, and the previous page stays untouched.
        import contextlib
        import fcntl
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()

        def failing_flock(fd, operation):
            raise OSError("lock unavailable")

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(fcntl, "flock", failing_flock), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("cannot lock output folder", buf.getvalue())
        self.assertEqual(self.page.read_text(), "previous page\n")

    def test_rollback_swap_after_check_restores_foreign_entry(self):
        # Another writer swaps the destination between
        # the rollback's ownership binding and the
        # capture: the capture is descriptor-bound and
        # re-verified, so the foreign entry ends back
        # at the destination, the previous page stays
        # under its backup name, and nothing foreign
        # is deleted or stranded under a scratch name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        real_link = os.link
        tampered = []
        swapped = []

        proc_trash_links = []

        real_exchange = module._rename_exchange

        def tampering_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not tampered:
                # Tamper with the staged inode after
                # the commit exchange: verification
                # hashes the published entry, fails,
                # and the rollback runs with the
                # staged entry still at the
                # destination.
                tampered.append(True)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        def swapping_link(src, dst, **kwargs):
            result = real_link(src, dst, **kwargs)
            if str(src).startswith("/proc/self/fd/") \
                    and str(dst).startswith(".trash-"):
                proc_trash_links.append(True)
            # The first descriptor link to a .trash-
            # name is the commit's publish link; the
            # second is the rollback's capture. Swap
            # only at the rollback's, so the run
            # reaches the rollback this test is about.
            if not swapped and len(proc_trash_links) == 2:
                swapped.append(True)
                dir_fd = kwargs["dst_dir_fd"]
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md",
                             os.O_CREAT | os.O_WRONLY, 0o600,
                             dir_fd=dir_fd)
                os.write(fd, b"foreign update\n")
                os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", swapping_link), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(tampered)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertTrue(swapped)
        self.assertEqual(self.page.read_text(),
                         "foreign update\n")
        backups = [n for n in os.listdir(out_dir)
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual((out_dir / backup).read_text(),
                             "previous page\n")
        self.assertEqual(
            [n for n in os.listdir(out_dir)
             if n.startswith(".trash-")], [])

    def test_staged_name_replacement_preserves_competing_update(self):
        # Descriptor links are unavailable and
        # another writer replaces the staged entry
        # with its own file after the first failed
        # link attempt: installation stays bound to
        # the staged descriptor, so the competing
        # bytes never reach the destination, the
        # publication fails, the competing file is
        # not deleted, and the previous page stays
        # under its backup name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        replaced = []

        def no_fd_link(fd, page_name, dir_fd, expected_id):
            if page_name.startswith(".trash-") and not replaced:
                replaced.append(True)
                for name in os.listdir(dir_fd):
                    if name.startswith(".tmp-"):
                        os.unlink(name, dir_fd=dir_fd)
                        fd2 = os.open(name,
                                      os.O_CREAT | os.O_WRONLY,
                                      0o600, dir_fd=dir_fd)
                        os.write(fd2, b"competing update\n")
                        os.close(fd2)
            return False

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  no_fd_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(replaced)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        # The captured previous page goes back to
        # the destination; the competing bytes
        # never do.
        self.assertEqual(self.page.read_text(), "previous page\n")
        backups = [n for n in os.listdir(self.root / "audit-page")
                   if n.startswith(".bak-")]
        self.assertEqual(backups, [])
        survivors = [
            (self.root / "audit-page" / n).read_text()
            for n in os.listdir(self.root / "audit-page")
            if n.startswith((".tmp-", ".trash-"))]
        self.assertIn("competing update\n", survivors)

    def test_copy_removed_after_link_leaves_no_substitute(self):
        # The receipt fails and the backup descriptor
        # link fails, so rollback restores through a
        # copy — but another writer removes the copy
        # name right after the copy is published:
        # the installed entry is the verified copy
        # itself, so the previous page stays restored
        # and no substitute appears.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link_fd = module._link_fd_into
        real_replace = os.replace
        real_readlink = os.readlink
        page_calls = []
        renamed = []
        removed = []

        real_exchange = module._rename_exchange

        def tampering_exchange(dir_fd, name_a, name_b):
            # Corrupt the published page in place
            # after the commit exchange: verification
            # hashes the published entry, fails, and
            # the rollback runs with the staged entry
            # still at the destination.
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not renamed:
                renamed.append(True)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        def removing_link_fd(fd, page_name, dir_fd, expected_id):
            if page_name != "eia-audit.md":
                return real_link_fd(fd, page_name, dir_fd,
                                    expected_id)
            page_calls.append(True)
            if len(page_calls) == 1:
                return False
            result = real_link_fd(fd, page_name, dir_fd,
                                  expected_id)
            removed.append(True)
            for name in os.listdir(dir_fd):
                if not name.startswith(".tmp-"):
                    continue
                st = os.stat(name, dir_fd=dir_fd,
                             follow_symlinks=False)
                if (st.st_dev, st.st_ino) == expected_id:
                    os.unlink(name, dir_fd=dir_fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  removing_link_fd), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(len(page_calls), 2)
        self.assertTrue(removed)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual((out_dir / "eia-audit.md").read_text(),
                         "previous page\n")
        backups = [n for n in os.listdir(out_dir)
                   if n.startswith(".bak-")]
        for backup in backups:
            self.assertEqual((out_dir / backup).read_text(),
                             "previous page\n")
    def test_alias_replacement_after_resolution_exits_2(self):
        # The alias resolves to mid/real-audit, and
        # another writer replaces mid with a different
        # ordinary directory before the caller walks
        # the resolved names: the walk must land on
        # the directories the resolution observed, so
        # the run refuses the folder (exit 2) instead
        # of reading the replacement audit.
        import contextlib
        import io
        from unittest import mock

        def make_audit(folder, title, notes):
            folder.mkdir(parents=True)
            (folder / "planned.csv").write_text("id,status\n1,planned\n")
            (folder / "notes.txt").write_text(notes)
            lines = []
            for name in ("planned.csv", "notes.txt"):
                digest = hashlib.sha256(
                    (folder / name).read_bytes()).hexdigest()
                lines.append(f"{digest}  {name}")
            (folder / "files.sha256").write_text(
                "\n".join(lines) + "\n")
            (folder / "summary.json").write_text(
                json.dumps(summary(title=title)))

        make_audit(self.root / "mid" / "real-audit",
                   "Real audit", "counts\n")
        make_audit(self.root / "replacement" / "real-audit",
                   "Replacement audit", "other counts\n")
        (self.root / "alias-audit").symlink_to("mid/real-audit")
        module = self._load_module()
        real_resolve = module._resolve_dir_alias
        swapped = []

        def swapping_resolve(root, root_fd, name):
            result = real_resolve(root, root_fd, name)
            if not swapped:
                swapped.append(True)
                os.rename(self.root / "mid", self.root / "mid-orig")
                os.rename(self.root / "replacement", self.root / "mid")
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_resolve_dir_alias",
                                  swapping_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "alias-audit"])
        self.assertEqual(code, 2, buf.getvalue())
        self.assertFalse(
            (self.root / "audit-page" / "alias-audit.md").exists())

    def test_receipt_failure_keeps_published_page_and_backup(self):
        # The page verifies and publishes but its
        # receipt path cannot be resolved (folder
        # renamed, no descriptor path): resolution
        # happens once, after retention, and its
        # failure reports a structured error without
        # undoing the committed page — the new page
        # stays published, the previous page stays
        # under the retained backup name the error
        # names, and no success receipt is printed.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_replace = os.replace
        real_readlink = os.readlink
        swapped = []

        real_exchange = module._rename_exchange

        def renaming_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not swapped:
                swapped.append(True)
                out_dir.rename(moved)
            return result

        def no_proc_readlink(path, *args, **kwargs):
            if str(path).startswith("/proc/self/fd/"):
                raise OSError("no proc here")
            return real_readlink(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  renaming_exchange), \
                mock.patch.object(os, "readlink", no_proc_readlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        # The committed page is not rolled back: the
        # new draft stays at the canonical name.
        self.assertIn("516",
                      (moved / "eia-audit.md").read_text())
        # The previous page survives under a retained
        # backup name, and the error names it.
        kept = [n for n in os.listdir(moved)
                if n.startswith(".bak-")
                and (moved / n).read_text()
                == "previous page\n"]
        self.assertEqual(len(kept), 1, os.listdir(moved))
        self.assertIn(kept[0], buf.getvalue())

    def test_root_is_opened_with_o_path(self):
        # The work root is anchored from "/" with
        # O_PATH descriptors: under the box jail the
        # root's ancestors carry no read grant, so an
        # O_RDONLY open of "/" would be denied and no
        # jailed run could read its folder.
        from unittest import mock
        module = self._load_module()
        real_open = os.open
        seen = []

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            seen.append((str(path), flags))
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(os, "open", recording_open):
            root_fd = module._open_root(self.root)
        try:
            self.assertTrue(seen)
            self.assertEqual(seen[0][0], "/")
            self.assertTrue(seen[0][1] & os.O_PATH)
            # The anchored descriptor still serves as a
            # dir_fd for the operations publication runs.
            os.mkdir("probe", dir_fd=root_fd)
            self.assertTrue((self.root / "probe").is_dir())
        finally:
            os.close(root_fd)

    def test_input_alias_resolves_through_the_bound_root(self):
        # The root pathname is swapped for a different
        # root while the folder alias is being
        # resolved: resolution walks the bound root
        # descriptor, so the run renders the bound
        # root's folder and the swapped-in root
        # receives nothing.
        import contextlib
        import io
        import shutil
        from unittest import mock
        (self.root / "alias").symlink_to("eia-audit",
                                         target_is_directory=True)
        module = self._load_module()
        moved_root = self.root.parent / (self.root.name + "-moved")
        real_readlink = os.readlink
        swapped = []

        def swapping_readlink(path, *args, **kwargs):
            if str(path) == "alias" and kwargs.get("dir_fd") is not None \
                    and not swapped:
                swapped.append(True)
                self.root.rename(moved_root)
                other = self.root / "eia-audit"
                other.mkdir(parents=True)
                for name in ("planned.csv", "notes.txt",
                             "files.sha256"):
                    shutil.copy(moved_root / "eia-audit" / name,
                                other / name)
                (other / "summary.json").write_text(json.dumps(
                    summary(planned_total=100,
                            withdrawn_or_vanished=50)))
            return real_readlink(path, *args, **kwargs)

        try:
            with mock.patch.dict(os.environ,
                                 {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                    mock.patch.object(os, "readlink",
                                      swapping_readlink), \
                    contextlib.redirect_stdout(io.StringIO()) as buf:
                code = module.main(["run.py", "alias"])
            bound_page = moved_root / "audit-page" / "alias.md"
            bound_text = bound_page.read_text() \
                if bound_page.exists() else ""
            other_page_exists = \
                (self.root / "audit-page" / "alias.md").exists()
        finally:
            if moved_root.exists():
                shutil.rmtree(self.root, ignore_errors=True)
                moved_root.rename(self.root)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("1.94%", bound_text)
        self.assertFalse(other_page_exists)

    def test_input_alias_with_dotdot_and_escape(self):
        # An alias target walking through a nested link
        # and a ".." resolves inside the root the way
        # the kernel resolves it; an alias escaping the
        # root is a bad folder.
        (self.root / "linkdir").symlink_to("eia-audit",
                                           target_is_directory=True)
        (self.root / "alias").symlink_to("linkdir/../eia-audit",
                                         target_is_directory=True)
        result = self.run_tool("alias")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertTrue((self.root / "audit-page" / "alias.md").is_file())
        (self.root / "escape").symlink_to("../outside",
                                          target_is_directory=True)
        result = self.run_tool("escape")
        self.assertEqual(result.returncode, 2,
                         result.stdout + result.stderr)


    def test_receipt_names_a_live_folder_ending_in_deleted(self):
        # The output folder is renamed mid-write to a
        # name ending in " (deleted)": the receipt
        # names the live folder this run wrote into,
        # instead of falling back to the old pathname.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out_dir = self.root / "audit-page"
        renamed = self.root / "published (deleted)"
        real_link = os.link
        swapped = []

        def renaming_link(src, dst, **kwargs):
            if not swapped and str(dst) == "eia-audit.md":
                swapped.append(True)
                out_dir.rename(renamed)
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", renaming_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        out = json.loads(buf.getvalue())
        self.assertEqual(out["page"],
                         str((renamed / "eia-audit.md").resolve()))
        self.assertTrue(Path(out["page"]).is_file())


    def test_receipt_refuses_a_fallback_that_names_another_folder(self):
        # No descriptor path is available and the
        # output folder was renamed mid-write, so the
        # fallback pathname no longer names the folder
        # that received the page: the run fails
        # (exit 4) rather than printing a receipt for
        # a page at a pathname it cannot verify.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link = os.link
        real_readlink = os.readlink
        swapped = []

        def renaming_link(src, dst, **kwargs):
            if not swapped and str(dst) == "eia-audit.md":
                swapped.append(True)
                out_dir.rename(moved)
            return real_link(src, dst, **kwargs)

        def no_proc_readlink(path, *args, **kwargs):
            if str(path).startswith("/proc/self/fd/"):
                raise OSError("no proc here")
            return real_readlink(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", renaming_link), \
                mock.patch.object(os, "readlink", no_proc_readlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())

    def test_output_symlink_inside_the_root_writes_there(self):
        # A page folder that is a symlink to another
        # folder inside the work root is followed by
        # walking the target from the root descriptor:
        # the page lands in the target folder.
        pages = self.root / "pages"
        pages.mkdir()
        (self.root / "audit-page").symlink_to("pages", target_is_directory=True)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((pages / "eia-audit.md").is_file())
        self.assertEqual(json.loads(result.stdout)["page"],
                         str((pages / "eia-audit.md").resolve()))

    def test_output_symlink_ignores_a_swapped_root_pathname(self):
        # The page folder is a symlink inside the
        # root, and the root pathname itself is
        # swapped for another root before the symlink
        # target is resolved: the target is resolved
        # component by component from the bound root
        # descriptor, never against the pathname, so
        # the swap cannot mix two roots — the page
        # lands in the bound root's target folder and
        # the swapped-in root receives nothing.
        import contextlib
        import io
        import shutil
        from unittest import mock
        module = self._load_module()
        (self.root / "pages").mkdir()
        (self.root / "audit-page").symlink_to("pages", target_is_directory=True)
        outside = Path(tempfile.mkdtemp())
        (outside / "pages").mkdir()
        moved_root = self.root.parent / (self.root.name + "-moved")
        real_mkdir = os.mkdir
        swapped = []

        def swapping_mkdir(path, mode=0o777, *, dir_fd=None):
            try:
                return real_mkdir(path, mode, dir_fd=dir_fd)
            except FileExistsError:
                if not swapped:
                    swapped.append(True)
                    self.root.rename(moved_root)
                    self.root.symlink_to(outside, target_is_directory=True)
                raise

        try:
            with mock.patch.dict(os.environ,
                                 {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                    mock.patch.object(os, "mkdir", swapping_mkdir), \
                    contextlib.redirect_stdout(io.StringIO()) as buf:
                code = module.main(["run.py", "eia-audit"])
            outside_files = list((outside / "pages").iterdir())
            bound_files = list((moved_root / "pages").iterdir()) \
                if moved_root.exists() else []
        finally:
            if self.root.is_symlink():
                self.root.unlink()
            if moved_root.exists():
                moved_root.rename(self.root)
            shutil.rmtree(outside, ignore_errors=True)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(outside_files, [])
        # The page lands in the bound root's target
        # folder, beside the tool's own publication
        # record for the page.
        self.assertEqual(
            sorted(p.name for p in bound_files),
            [".audit-page-published-"
             + hashlib.sha256(b"eia-audit.md").hexdigest(),
             "eia-audit.md"])

    def test_fifo_manifest_exits_3_without_blocking(self):
        # A named pipe matching *.sha256 is not a
        # regular file: it is unreadable (exit 3)
        # promptly, instead of blocking forever
        # waiting for a writer.
        os.mkfifo(self.folder / "fifo.sha256")
        env = dict(os.environ, AUDIT_PAGE_WORK_ROOT=str(self.root))
        result = subprocess.run(
            [sys.executable, str(TOOL), "eia-audit"],
            capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("fifo.sha256", json.loads(result.stdout)["mismatch"][0])
        self.assertFalse(self.page.exists())

    def test_listed_file_swapped_for_outside_symlink_mid_open_exits_3(self):
        # The listed file is swapped for a symlink to
        # an outside file with identical bytes at the
        # moment it is opened: the descriptor walk
        # refuses the swapped component, so the gate
        # reports a mismatch instead of vouching for
        # bytes the folder does not hold.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        outside = self.root / "outside-notes.txt"
        outside.write_text("counts\n")
        real_open = os.open
        swapped = []

        def swapping_open(path, flags, mode=0o777, *, dir_fd=None):
            if path == "notes.txt" and dir_fd is not None and not swapped:
                swapped.append(True)
                (self.folder / "notes.txt").unlink()
                (self.folder / "notes.txt").symlink_to(outside)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "open", swapping_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 3, buf.getvalue())
        self.assertIn("notes.txt", json.loads(buf.getvalue())["mismatch"])
        self.assertFalse(self.page.exists())

    def test_summary_symlink_outside_the_folder_exits_2(self):
        # summary.json is a symlink to a valid
        # summary in a sibling folder: the figures
        # would come from a file this folder does not
        # hold, so the summary is bad (exit 2). A
        # symlink staying inside the folder still
        # reads.
        sibling = self.root / "sibling"
        sibling.mkdir()
        (sibling / "summary.json").write_text(json.dumps(summary()))
        (self.folder / "summary.json").unlink()
        (self.folder / "summary.json").symlink_to(sibling / "summary.json")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(self.page.exists())
        (self.folder / "summary.json").unlink()
        (self.folder / "real-summary.json").write_text(json.dumps(summary()))
        (self.folder / "summary.json").symlink_to("real-summary.json")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_manifest_symlink_outside_the_folder_exits_3(self):
        # The manifest is a symlink to a manifest in
        # a sibling folder whose hashes are correct:
        # the gate vouches only for manifests the
        # folder holds, so it is unreadable (exit 3).
        sibling = self.root / "sibling"
        sibling.mkdir()
        (sibling / "files.sha256").write_text(
            (self.folder / "files.sha256").read_text())
        (self.folder / "files.sha256").unlink()
        (self.folder / "files.sha256").symlink_to(sibling / "files.sha256")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertFalse(self.page.exists())

    @unittest.skipIf(os.geteuid() == 0, "root reads through chmod")
    def test_unreadable_folder_metadata_exits_3_not_a_traceback(self):
        # The folder can be entered but not listed:
        # the summary still reads, but enumerating
        # the manifests fails. That is an unreadable
        # manifest (exit 3) with structured JSON, not
        # an unhandled PermissionError.
        self.folder.chmod(0o111)
        try:
            result = self.run_tool("eia-audit")
        finally:
            self.folder.chmod(0o755)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("mismatch", json.loads(result.stdout))
        self.assertFalse(self.page.exists())

    def test_pipe_in_filename_is_escaped_in_the_page_table(self):
        # "a|b.txt" is a legal filename; rendered
        # raw it would split its table row into an
        # extra cell. The page escapes the pipe in
        # the filename cell while the hash gate
        # still verifies the real name.
        (self.folder / "a|b.txt").write_text("pipe\n")
        names = ["planned.csv", "notes.txt", "a|b.txt"]
        lines = []
        for name in names:
            digest = hashlib.sha256(
                (self.folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text("\n".join(lines) + "\n")
        self.write_summary(summary(files=names))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        page = self.page.read_text()
        self.assertIn("| a\\|b.txt |", page)
        self.assertNotIn("| a|b.txt |", page)

    def test_a_count_with_thousands_of_digits_exits_2(self):
        # A JSON integer past Python's digit limit
        # makes the decoder raise ValueError: that is
        # invalid input (exit 2) with structured
        # JSON, not a traceback.
        text = json.dumps(summary()).replace(
            '"planned_total": 516',
            '"planned_total": 1' + "0" * 4300)
        (self.folder / "summary.json").write_text(text)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("error", json.loads(result.stdout))
        self.assertFalse(self.page.exists())

    def test_manifest_filename_with_vertical_tab_verifies(self):
        # A vertical tab is legal inside a filename
        # but str.splitlines() treats it as a line
        # break, which would truncate the manifest
        # entry's name. Splitting on newline only
        # keeps the name whole; a CRLF manifest
        # still parses.
        (self.folder / "a\x0bb.txt").write_text("vtab\n")
        names = ["planned.csv", "notes.txt", "a\x0bb.txt"]
        lines = []
        for name in names:
            digest = hashlib.sha256(
                (self.folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text(
            "\r\n".join(lines) + "\r\n")
        self.write_summary(summary(files=names))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["files_checked"], 3)


    def test_dangling_link_through_missing_dotdot_exits_3(self):
        # "missing/../notes.txt" names nothing when
        # "missing" does not exist: the kernel cannot
        # traverse it, so the gate must not verify the
        # normalized path normpath() would invent.
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to("missing/../notes.txt")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3,
                         result.stdout + result.stderr)
        self.assertIn("notes.txt",
                      json.loads(result.stdout)["mismatch"])

    def test_link_through_existing_dotdot_verifies(self):
        # The same shape through a directory that does
        # exist is an ordinary in-folder link and the
        # gate verifies the file it names.
        (self.folder / "sub").mkdir()
        (self.folder / "notes.txt").unlink()
        (self.folder / "real.txt").write_text("counts\n")
        (self.folder / "notes.txt").symlink_to("sub/../real.txt")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)

    def test_deeply_nested_summary_json_exits_2(self):
        # A field nested past the decoder's recursion
        # limit raises RecursionError, not ValueError:
        # invalid input (exit 2), not a traceback.
        nested = "[" * 20000 + "]" * 20000
        text = json.dumps(summary()).replace(
            '"planned_total": 516', f'"planned_total": {nested}')
        (self.folder / "summary.json").write_text(text)
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2,
                         result.stdout + result.stderr)
        self.assertIn("error", json.loads(result.stdout))

    def test_carriage_return_in_filename_is_escaped_in_the_page(self):
        # An interior carriage return is legal in a
        # filename and survives the manifest reader
        # (only a trailing one is the CRLF case);
        # rendered raw it would split the table row.
        (self.folder / "a\rb.txt").write_text("cr\n")
        names = ["planned.csv", "notes.txt", "a\rb.txt"]
        lines = []
        for name in names:
            digest = hashlib.sha256(
                (self.folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text(
            "\n".join(lines) + "\n")
        self.write_summary(summary(files=names))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        page = self.page.read_text()
        self.assertIn("| a\\rb.txt |", page)

    def test_nul_in_listed_filename_exits_2(self):
        # A NUL in a listed name would make the gate's
        # stat raise ValueError instead of OSError:
        # the summary is rejected before verification.
        self.write_summary(summary(
            files=["planned.csv", "notes.txt", "a\x00b.txt"]))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 2,
                         result.stdout + result.stderr)

    def test_page_refuses_to_overwrite_a_verified_input(self):
        # When the input folder is the output folder
        # and lists the page name itself, publishing
        # would replace the verified input with the
        # generated page: refuse (exit 4) and leave
        # the input bytes untouched.
        folder = self.root / "audit-page"
        folder.mkdir()
        (folder / "audit-page.md").write_text("source data\n")
        digest = hashlib.sha256(b"source data\n").hexdigest()
        (folder / "files.sha256").write_text(
            f"{digest}  audit-page.md\n")
        (folder / "summary.json").write_text(
            json.dumps(summary(files=["audit-page.md"])))
        result = self.run_tool("audit-page")
        self.assertEqual(result.returncode, 4,
                         result.stdout + result.stderr)
        self.assertEqual((folder / "audit-page.md").read_text(),
                         "source data\n")


    def test_published_entry_swapped_for_fifo_exits_4(self):
        # The published entry is replaced by a FIFO
        # between the commit and the verification
        # open: the open must not block waiting for a
        # writer, the run fails (exit 4) instead of
        # vouching for the entry, and the foreign
        # entry is left in place.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        real_open = os.open
        swapped = []
        committed = []
        open_flags = []

        def committing_link(src, dst, **kwargs):
            result = real_link(src, dst, **kwargs)
            if str(dst) == "eia-audit.md":
                committed.append(True)
            return result

        def fifo_open(path, flags, mode=0o777, *, dir_fd=None):
            # Install the FIFO at the verification
            # open itself, after the commit's identity
            # check has passed: an open without
            # O_NONBLOCK would block here waiting for
            # a writer instead of failing.
            if str(path) == "eia-audit.md" and dir_fd is not None \
                    and committed and not swapped:
                swapped.append(True)
                open_flags.append(flags)
                os.unlink(path, dir_fd=dir_fd)
                os.mkfifo(path, dir_fd=dir_fd)
                if not flags & os.O_NONBLOCK:
                    # Fail fast instead of blocking in
                    # the real open on a writerless FIFO.
                    raise AssertionError(
                        "verification open lost O_NONBLOCK")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", committing_link), \
                mock.patch.object(os, "open", fifo_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(committed)
        self.assertTrue(swapped)
        self.assertTrue(open_flags[0] & os.O_NONBLOCK)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertTrue(self.page.exists())
        self.assertFalse(self.page.is_file())

    def test_large_listed_file_verifies_by_streaming_hash(self):
        # A listed file far larger than the read
        # chunk verifies: the gate streams the hash
        # from the descriptor instead of buffering
        # the whole file.
        blob = os.urandom(8 * 1024 * 1024)
        (self.folder / "big.bin").write_bytes(blob)
        names = ["planned.csv", "notes.txt", "big.bin"]
        lines = []
        for name in names:
            digest = hashlib.sha256(
                (self.folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text(
            "\n".join(lines) + "\n")
        self.write_summary(summary(files=names))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["files_checked"], 3)


    def test_absolute_link_with_trailing_dot_exits_3(self):
        # An absolute target ending in "/." carries a
        # directory requirement: the kernel refuses to
        # open the regular file through it (ENOTDIR),
        # so the gate must not verify the file the
        # dropped "." would have named.
        (self.folder / "real.txt").write_text("counts\n")
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to(
            str(self.folder / "real.txt") + "/.")
        lines = []
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256(
                (self.folder / name).read_bytes()
                if name == "planned.csv"
                else b"counts\n").hexdigest()
            lines.append(f"{digest}  {name}")
        (self.folder / "files.sha256").write_text(
            "\n".join(lines) + "\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 3,
                         result.stdout + result.stderr)
        self.assertFalse(self.page.exists())

    def test_plain_absolute_link_verifies(self):
        # The same absolute target without the trailing
        # directory requirement is an ordinary
        # in-folder link and verifies.
        (self.folder / "real.txt").write_text("counts\n")
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to(
            str(self.folder / "real.txt"))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)

    def test_link_through_dot_alias_verifies(self):
        # "alias" points at the bound folder itself
        # ("."): traversal continuing from the folder
        # through the alias is valid, and the file it
        # names verifies.
        (self.folder / "real.txt").write_text("counts\n")
        (self.folder / "alias").symlink_to(".")
        (self.folder / "notes.txt").unlink()
        (self.folder / "notes.txt").symlink_to("alias/real.txt")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)

    def test_page_refuses_to_replace_a_listed_symlink(self):
        # The listed page name is a symlink inside the
        # output folder: replacing it would remove the
        # verified input's entry (its target's identity
        # is what the gate recorded, never the link's),
        # so publication refuses and the link survives.
        folder = self.root / "audit-page"
        folder.mkdir()
        (folder / "target.txt").write_text("source data\n")
        (folder / "audit-page.md").symlink_to("target.txt")
        digest = hashlib.sha256(b"source data\n").hexdigest()
        (folder / "files.sha256").write_text(
            f"{digest}  audit-page.md\n")
        (folder / "summary.json").write_text(
            json.dumps(summary(files=["audit-page.md"])))
        result = self.run_tool("audit-page")
        self.assertEqual(result.returncode, 4,
                         result.stdout + result.stderr)
        self.assertTrue((folder / "audit-page.md").is_symlink())
        self.assertEqual((folder / "target.txt").read_text(),
                         "source data\n")

    def test_folder_component_swap_during_acquisition_exits_2(self):
        # The selected folder is an alias resolving
        # through an intermediate directory, and that
        # intermediate component is swapped for a
        # symlink to a different, internally consistent
        # audit while the folder is being acquired:
        # acquisition binds the directory that passed
        # the containment check, so the swap fails the
        # run (exit 2) instead of rendering the wrong
        # audit through the swapped intermediate.
        import contextlib
        import io
        from unittest import mock

        def make_audit(folder, title, notes):
            folder.mkdir(parents=True)
            (folder / "planned.csv").write_text(
                "id,status\n1,planned\n")
            (folder / "notes.txt").write_text(notes)
            lines = []
            for name in ("planned.csv", "notes.txt"):
                digest = hashlib.sha256(
                    (folder / name).read_bytes()).hexdigest()
                lines.append(f"{digest}  {name}")
            (folder / "files.sha256").write_text(
                "\n".join(lines) + "\n")
            (folder / "summary.json").write_text(
                json.dumps(summary(title=title)))

        make_audit(self.root / "mid" / "real-audit",
                   "Real audit", "counts\n")
        make_audit(self.root / "other-mid" / "real-audit",
                   "Other audit", "other counts\n")
        (self.root / "alias-audit").symlink_to("mid/real-audit")
        module = self._load_module()
        real_stat = os.stat
        swapped = []

        def swapping_stat(path, *args, **kwargs):
            # Fire on the intermediate component after
            # the descriptor resolution has observed it
            # once as a directory: the walk stats it
            # again relative to the root descriptor, and
            # the swap lands between that observation
            # and the walk continuing through it. (A
            # swap before any observation is what the
            # alias names at resolution time; a swap
            # after observation must fail the run.)
            hit = (path == "mid" and kwargs.get("dir_fd") is not None) \
                or (kwargs.get("dir_fd") is None
                    and str(path).endswith("real-audit"))
            if hit:
                swapped.append(True)
                if len(swapped) == 2:
                    os.rename(self.root / "mid",
                              self.root / "mid-orig")
                    (self.root / "mid").symlink_to("other-mid")
            return real_stat(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "stat", swapping_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "alias-audit"])
        self.assertTrue(swapped)
        self.assertEqual(code, 2, buf.getvalue())
        self.assertFalse(
            (self.root / "audit-page" / "alias-audit.md").exists())

    def test_manifest_enumeration_uses_the_bound_folder(self):
        # The folder pathname is swapped for a symlink
        # to a consistent folder after the input folder
        # is bound: manifest names still come from the
        # bound folder, whose two manifests conflict,
        # so the gate fails (exit 3) and writes no page
        # instead of verifying against the swapped-in
        # folder's manifest.
        import contextlib
        import io
        from unittest import mock
        good = hashlib.sha256(b"counts\n").hexdigest()
        bad = hashlib.sha256(b"forged\n").hexdigest()
        (self.folder / "second.sha256").write_text(
            f"{bad}  notes.txt\n")
        other = self.root / "other-audit"
        other.mkdir()
        (other / "planned.csv").write_text("id,status\n1,planned\n")
        (other / "notes.txt").write_text("counts\n")
        lines = []
        for name in ("planned.csv", "notes.txt"):
            digest = hashlib.sha256(
                (other / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (other / "files.sha256").write_text("\n".join(lines) + "\n")
        (other / "summary.json").write_text(json.dumps(summary()))
        module = self._load_module()
        real_listdir = os.listdir
        swapped = []

        def swapping_listdir(path=None):
            if not swapped:
                swapped.append(True)
                os.rename(self.folder, self.root / "eia-audit-orig")
                (self.root / "eia-audit").symlink_to("other-audit")
            return real_listdir(path)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "listdir", swapping_listdir), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(swapped)
        self.assertEqual(code, 3, buf.getvalue())
        self.assertFalse(self.page.exists())

    def test_staged_name_substitution_cannot_install_foreign_bytes(self):
        # The first descriptor link fails and another
        # writer substitutes the staged entry around
        # any name-based link: installation stays
        # bound to the staged descriptor (restaged
        # from memory), so the verified page is
        # published and the foreign bytes never sit
        # at the destination.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link_fd = module._link_fd_into
        real_link = os.link
        failed_once = []
        substituted = []

        def flaky_link_fd(fd, page_name, dir_fd, expected_id):
            if page_name.startswith(".trash-") and not failed_once:
                failed_once.append(True)
                return False
            return real_link_fd(fd, page_name, dir_fd, expected_id)

        def substituting_link(src, dst, **kwargs):
            if str(src).startswith(".tmp-") and \
                    str(dst) == "eia-audit.md" and not substituted:
                substituted.append(True)
                dir_fd = kwargs["src_dir_fd"]
                os.unlink(src, dir_fd=dir_fd)
                fd = os.open(src, os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd)
                os.write(fd, b"foreign bytes\n")
                os.close(fd)
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  flaky_link_fd), \
                mock.patch.object(os, "link", substituting_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(failed_once)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("page_sha256", buf.getvalue())
        self.assertIn("516", self.page.read_text())
        self.assertNotIn("foreign bytes", self.page.read_text())

    def test_success_keeps_a_foreign_replacement_at_the_backup_name(self):
        # Another writer replaces the backup entry
        # after the commit: retiring the backup on
        # success checks its identity first, so the
        # foreign replacement survives instead of
        # being unlinked by name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link = os.link
        replaced = []

        real_exchange = module._rename_exchange

        def replacing_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not replaced:
                replaced.append(True)
                for name in os.listdir(dir_fd):
                    if name.startswith(".bak-"):
                        os.unlink(name, dir_fd=dir_fd)
                        fd = os.open(name,
                                     os.O_CREAT | os.O_WRONLY,
                                     0o600, dir_fd=dir_fd)
                        os.write(fd, b"foreign backup\n")
                        os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  replacing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(replaced)
        self.assertEqual(code, 0, buf.getvalue())
        backups = [n for n in os.listdir(self.root / "audit-page")
                   if n.startswith(".bak-")]
        # The foreign replacement survives under its
        # own .bak- name, and the replaced previous
        # page — not this tool's own draft — is
        # retained under the .bak- name the receipt
        # reports instead of being discarded.
        foreign = [n for n in backups
                   if (self.root / "audit-page" / n).read_text()
                   == "foreign backup\n"]
        self.assertEqual(len(foreign), 1)
        receipt = json.loads(buf.getvalue())
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertIn(kept.name, backups)
        self.assertEqual(kept.read_text(), "previous page\n")
        self.assertEqual(len(backups), 2)

    def test_restore_copy_never_deletes_a_competing_update(self):
        # The receipt fails, the backup descriptor
        # link fails, and another writer installs
        # its update while the rollback restores
        # through a copy: the copy is published only
        # from its descriptor, so the competing
        # update is left in place instead of being
        # removed as if it were the substituted
        # copy.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out_dir = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_link_fd = module._link_fd_into
        real_link = os.link
        real_readlink = os.readlink
        page_calls = []
        renamed = []

        def no_proc_readlink(path, *args, **kwargs):
            if str(path).startswith("/proc/self/fd/"):
                raise OSError("no proc here")
            return real_readlink(path, *args, **kwargs)

        def install_writer(dir_fd):
            try:
                os.unlink("eia-audit.md", dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            fd = os.open("eia-audit.md",
                         os.O_CREAT | os.O_WRONLY, 0o600,
                         dir_fd=dir_fd)
            os.write(fd, b"writer update\n")
            os.close(fd)

        def racing_link_fd(fd, page_name, dir_fd, expected_id):
            if page_name != "eia-audit.md":
                return real_link_fd(fd, page_name, dir_fd,
                                    expected_id)
            # The commit publishes by atomic exchange:
            # the first page-name link is the
            # rollback's backup link, the second is
            # the copy's publication.
            page_calls.append(True)
            if len(page_calls) == 2:
                install_writer(dir_fd)
            return False

        real_exchange = module._rename_exchange

        def racing_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not renamed:
                renamed.append(True)
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  racing_link_fd), \
                mock.patch.object(module, "_rename_exchange",
                                  racing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(len(page_calls), 2)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual((out_dir / "eia-audit.md").read_text(),
                         "writer update\n")
        backups = [n for n in os.listdir(out_dir)
                   if n.startswith(".bak-")]
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual((out_dir / backup).read_text(),
                             "previous page\n")

    def test_registry_name_holding_verified_evidence_is_left_alone(self):
        # The input folder is the output folder and
        # lists a verified file at the registry
        # pathname: registry writes check identity
        # first, so the evidence bytes survive the
        # run untouched.
        tag = hashlib.sha256(b"audit-page.md").hexdigest()
        registry_name = f".own-{tag}.tmp"
        folder = self.root / "audit-page"
        folder.mkdir()
        (folder / "planned.csv").write_text("id,status\n1,planned\n")
        (folder / registry_name).write_text("evidence bytes\n")
        lines = []
        for name in ("planned.csv", registry_name):
            digest = hashlib.sha256(
                (folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(
            summary(files=["planned.csv", registry_name])))
        result = self.run_tool("audit-page")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual((folder / registry_name).read_text(),
                         "evidence bytes\n")
        self.assertTrue((folder / "audit-page.md").exists())

    def test_registry_evidence_survives_a_rerun_with_previous_page(self):
        # Same shared input/output layout, but the
        # second run replaces an existing page: the
        # capture path's registry writes must honor
        # the evidence guard too, so the verified
        # bytes survive and a third run still passes
        # its hash gate.
        tag = hashlib.sha256(b"audit-page.md").hexdigest()
        registry_name = f".own-{tag}.tmp"
        folder = self.root / "audit-page"
        folder.mkdir()
        (folder / "planned.csv").write_text("id,status\n1,planned\n")
        (folder / registry_name).write_text("evidence bytes\n")
        lines = []
        for name in ("planned.csv", registry_name):
            digest = hashlib.sha256(
                (folder / name).read_bytes()).hexdigest()
            lines.append(f"{digest}  {name}")
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(
            summary(files=["planned.csv", registry_name])))
        first = self.run_tool("audit-page")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        second = self.run_tool("audit-page")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual((folder / registry_name).read_text(),
                         "evidence bytes\n")
        third = self.run_tool("audit-page")
        self.assertEqual(third.returncode, 0,
                         third.stdout + third.stderr)
        self.assertEqual((folder / registry_name).read_text(),
                         "evidence bytes\n")

    def test_registry_symlink_to_verified_evidence_is_preserved(self):
        # The registry pathname holds a listed
        # symlink whose target is verified evidence:
        # the empty-registry rewrite must not unlink
        # the link, and the next run's hash gate
        # still passes.
        tag = hashlib.sha256(b"audit-page.md").hexdigest()
        registry_name = f".own-{tag}.tmp"
        folder = self.root / "audit-page"
        folder.mkdir()
        (folder / "planned.csv").write_text("id,status\n1,planned\n")
        (folder / registry_name).symlink_to("planned.csv")
        digest = hashlib.sha256(
            (folder / "planned.csv").read_bytes()).hexdigest()
        lines = [f"{digest}  planned.csv",
                 f"{digest}  {registry_name}"]
        (folder / "files.sha256").write_text("\n".join(lines) + "\n")
        (folder / "summary.json").write_text(json.dumps(
            summary(files=["planned.csv", registry_name])))
        result = self.run_tool("audit-page")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertTrue((folder / registry_name).is_symlink())
        second = self.run_tool("audit-page")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertTrue((folder / registry_name).is_symlink())

    def test_output_alias_to_the_work_root_renders(self):
        # audit-page is a symlink to the work root
        # itself: the output descriptor is opened
        # readably through the bound root, so the
        # fail-closed lock can be taken and the
        # page renders at the root.
        (self.root / "audit-page").symlink_to(".")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertIn("516",
                      (self.root / "eia-audit.md").read_text())

    def test_foreign_moved_entry_is_named_in_the_error(self):
        # The commit's capture displaces a competing
        # entry that cannot go back because a
        # second writer took the destination: the
        # error names where the competing entry is
        # kept, not only the backup.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_replace = os.replace
        displaced = []

        real_exchange = module._rename_exchange

        def displacing_exchange(dir_fd, name_a, name_b):
            if not displaced:
                displaced.append(True)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md",
                             os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd)
                os.write(fd, b"competing entry\n")
                os.close(fd)
                result = real_exchange(dir_fd, name_a, name_b)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md",
                             os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd)
                os.write(fd, b"second writer\n")
                os.close(fd)
                return result
            return real_exchange(dir_fd, name_a, name_b)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  displacing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(displaced)
        self.assertEqual(code, 4, buf.getvalue())
        match = re.search(r"competing entry is kept as (\S+)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        kept = self.root / "audit-page" / match.group(1)
        self.assertEqual(kept.read_text(), "competing entry\n")
        self.assertEqual(self.page.read_text(), "second writer\n")

    def test_write_failure_on_close_exits_4_not_a_traceback(self):
        # The staged write fails as the file object
        # is created: the temp identity is bound
        # before writing, so cleanup removes the
        # partial file and the run exits 4 instead
        # of raising UnboundLocalError.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()

        def failing_fdopen(fd, *args, **kwargs):
            # Accept the write, then fail as the
            # buffered stream closes: cleanup must
            # still remove the partial file and exit
            # 4, not raise from the cleanup itself.
            class CloseFailingStream:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    closed.append(True)
                    os.close(fd)
                    raise OSError("write failed on close")

                def write(self, data):
                    return len(data)

                def fileno(self):
                    return fd

            return CloseFailingStream()

        closed = []
        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "fdopen", failing_fdopen), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(closed)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertFalse(self.page.exists())
        leftovers = [n for n in os.listdir(self.root / "audit-page")
                     if n.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

    def test_restore_captured_never_replaces_a_competing_directory(self):
        # A directory is restored while a competing
        # empty directory appears at the destination
        # after the absence check: the rename does
        # not replace, so the competing directory
        # keeps its identity and the captured entry
        # stays under its captured name.
        from unittest import mock
        module = self._load_module()
        out = self.root / "out"
        out.mkdir()
        captured = out / ".trash-x.tmp"
        captured.mkdir()
        (captured / "marker").write_text("captured\n")
        competing = out / "eia-audit.md"
        competing.mkdir()
        competing_id = (competing.stat().st_dev,
                        competing.stat().st_ino)
        real_stat = os.stat
        lied = []

        def lying_stat(path, *args, **kwargs):
            if str(path) == "eia-audit.md" and not lied:
                lied.append(True)
                raise FileNotFoundError(path)
            return real_stat(path, *args, **kwargs)

        dir_fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with mock.patch.object(os, "stat", lying_stat):
                restored = module._restore_captured(
                    dir_fd, ".trash-x.tmp", "eia-audit.md")
        finally:
            os.close(dir_fd)
        self.assertTrue(lied)
        self.assertFalse(restored)
        self.assertEqual((competing.stat().st_dev,
                          competing.stat().st_ino), competing_id)
        self.assertEqual((captured / "marker").read_text(),
                         "captured\n")

    def test_unregistered_trash_with_another_name_survives_the_sweep(self):
        # A .trash- entry with a second name but no
        # registry proof is not this tool's scratch
        # to reconcile: the sweep leaves both names
        # in place.
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        out = self.root / "audit-page"
        out.mkdir()
        trash = out / f".trash-{tag}-abcdef012345.tmp"
        trash.write_text("not yours\n")
        os.link(trash, out / "kept-name")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(trash.read_text(), "not yours\n")
        self.assertEqual((out / "kept-name").read_text(),
                         "not yours\n")

    def test_restage_write_failure_leaves_no_partial_scratch(self):
        # The first descriptor link fails and the
        # restage write fails: the new scratch
        # inode is tracked from creation, so the
        # partial file is removed, the previous
        # page is restored, and no .tmp- entry is
        # left behind.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link_fd = module._link_fd_into
        real_write = os.write
        failed_once = []
        write_failed = []

        def flaky_link_fd(fd, page_name, dir_fd, expected_id):
            if page_name.startswith(".trash-") and not failed_once:
                failed_once.append(True)
                return False
            return real_link_fd(fd, page_name, dir_fd, expected_id)

        def failing_write(fd, data):
            if len(data) > 500 and failed_once \
                    and not write_failed:
                write_failed.append(True)
                raise OSError("restage write failed")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  flaky_link_fd), \
                mock.patch.object(os, "write", failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(failed_once)
        self.assertTrue(write_failed)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "previous page\n")
        leftovers = [n for n in os.listdir(self.root / "audit-page")
                     if n.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

    def test_restore_captured_never_installs_a_substituted_capture(self):
        # The capture name is swapped for a substitute
        # after its identity is recorded: the restore
        # binds the entry by descriptor, sees the
        # identity mismatch, and installs nothing.
        from unittest import mock
        module = self._load_module()
        out = self.root / "out"
        out.mkdir()
        captured = out / ".trash-x.tmp"
        captured.write_text("captured page\n")
        real_stat = os.stat
        swapped = []

        def swapping_stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            if str(path) == ".trash-x.tmp" and not swapped:
                swapped.append(True)
                captured.unlink()
                captured.write_text("substitute\n")
            return result

        dir_fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with mock.patch.object(os, "stat", swapping_stat):
                restored = module._restore_captured(
                    dir_fd, ".trash-x.tmp", "eia-audit.md")
        finally:
            os.close(dir_fd)
        self.assertTrue(swapped)
        self.assertFalse(restored)
        self.assertFalse((out / "eia-audit.md").exists())
        self.assertEqual(captured.read_text(), "substitute\n")

    def test_restage_identity_failure_reaches_rollback(self):
        # The descriptor link fails and the restage's
        # identity read raises: the OSError reaches
        # rollback (exit 4, previous page restored)
        # instead of an UnboundLocalError in cleanup.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_open = os.open
        real_fstat = os.fstat
        restage_fds = set()

        def tracking_open(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if str(path).startswith(".tmp-") and \
                    flags & os.O_RDWR:
                restage_fds.add(fd)
            return fd

        def failing_fstat(fd):
            if fd in restage_fds:
                raise OSError("identity read failed")
            return real_fstat(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  lambda *a: False), \
                mock.patch.object(os, "open", tracking_open), \
                mock.patch.object(os, "fstat", failing_fstat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(restage_fds)
        self.assertEqual(code, 4, buf.getvalue())
        # Rollback restores the canonical page itself:
        # the previous bytes sit at self.page, not
        # merely under some backup name in the folder.
        self.assertTrue(self.page.is_file(),
                        os.listdir(self.root / "audit-page"))
        self.assertEqual(self.page.read_text(), "previous page\n")


    def test_registry_fifo_fails_fast_and_operator_file_survives(self):
        # A FIFO at the registry pathname must not hang
        # a registry write, and an operator file there
        # ("notes") is not this tool's registry: a run
        # leaves both untouched instead of appending,
        # truncating, or unlinking them.
        import stat as stat_mod
        (self.root / "audit-page").mkdir()
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        registry = out / f".own-{tag}.tmp"
        registry.write_text("notes\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(registry.read_text(), "notes\n")
        registry.unlink()
        os.mkfifo(registry)
        result = subprocess.run(
            [sys.executable, str(TOOL), "eia-audit"],
            capture_output=True, text=True, timeout=30,
            env=dict(os.environ,
                     AUDIT_PAGE_WORK_ROOT=str(self.root)))
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertTrue(stat_mod.S_ISFIFO(registry.stat().st_mode))

    def test_owned_empty_registry_is_cleaned_up(self):
        # A registry this tool created (header only, no
        # live records) is still removed by a run; an
        # owned registry records scratch it created.
        (self.root / "audit-page").mkdir()
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        registry = out / f".own-{tag}.tmp"
        registry.write_text(f"# audit-page registry {tag}\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertFalse(registry.exists())

    def test_restore_captured_rejects_a_swapped_capture(self):
        # A capture name swapped before the restore is
        # never installed when the caller names the
        # identity it captured.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        captured = out / ".trash-x.tmp"
        captured.write_text("previous page\n")
        st = captured.stat()
        # Entry identity, not (dev, ino) alone: the
        # substitute may reuse the freed inode number
        # on filesystems that recycle it immediately.
        expected = module._entry_id(st)
        captured.unlink()
        captured.write_text("substitute\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            restored = module._restore_captured(
                dir_fd, ".trash-x.tmp", "eia-audit.md", expected)
        finally:
            os.close(dir_fd)
        self.assertFalse(restored)
        self.assertFalse((out / "eia-audit.md").exists())
        self.assertEqual(captured.read_text(), "substitute\n")

    def test_restore_captured_restores_the_symlink_itself(self):
        # Restoring a captured symlink installs the
        # link entry, not a hard link to its target.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        (out / "target.txt").write_text("target\n")
        captured = out / ".trash-x.tmp"
        os.symlink("target.txt", captured)
        link_id = module._entry_id(captured.lstat())
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            restored = module._restore_captured(
                dir_fd, ".trash-x.tmp", "eia-audit.md", link_id)
        finally:
            os.close(dir_fd)
        self.assertTrue(restored)
        page = out / "eia-audit.md"
        self.assertTrue(page.is_symlink())
        self.assertEqual(os.readlink(page), "target.txt")
        self.assertFalse(captured.exists())

    def test_rerun_replaces_page_without_an_absent_window(self):
        # An ordinary rerun publishes by atomic
        # exchange: the exchange is what installs the
        # new page, and the previous page is exchanged
        # out under the capture name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        exchanges = []
        real_exchange = module._rename_exchange

        def recording_exchange(dir_fd, name_a, name_b):
            exchanges.append((name_a, name_b))
            # The previous page must still be visible
            # at the canonical path when the exchange
            # starts, and the exchange itself must
            # succeed: a regression that frees the
            # path first and recovers through the
            # fallback would fail here instead of
            # passing on a recorded call alone.
            self.assertEqual(self.page.read_text(),
                             "previous page\n")
            result = real_exchange(dir_fd, name_a, name_b)
            self.assertTrue(result)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  recording_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertTrue(exchanges)
        self.assertNotEqual(self.page.read_text(), "previous page\n")

    def test_competing_update_during_publish_is_preserved(self):
        # A competing writer replaces the page between
        # the backup and the atomic exchange: the
        # exchange swaps the competing entry out, the
        # publish swaps it back, and the run refuses
        # without displacing it.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        swapped = []

        def competing_exchange(dir_fd, name_a, name_b):
            if not swapped:
                swapped.append(True)
                staging = self.root / "audit-page" / ".peer.tmp"
                staging.write_text("competing update\n")
                os.replace(staging, self.page)
            return real_exchange(dir_fd, name_a, name_b)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  competing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(),
                         "competing update\n")
        survivors = []
        for name in os.listdir(self.root / "audit-page"):
            path = self.root / "audit-page" / name
            if path.is_file() and \
                    path.read_text() == "previous page\n":
                survivors.append(name)
        self.assertTrue(survivors,
                        os.listdir(self.root / "audit-page"))

    def test_receipt_failure_after_backup_name_removed_recovers(self):
        # The retained backup name is removed while
        # the receipt path is being resolved and
        # resolution then fails: the previous page is
        # recovered through the bound recovery
        # descriptor under a fresh verified name
        # instead of being freed with the descriptor,
        # and the error names that name.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out = self.root / "audit-page"
        real_effective = module._effective_dir_path

        def removing_effective(dir_fd, fallback):
            for name in os.listdir(out):
                if name.startswith(".bak-"):
                    os.unlink(out / name)
            staging = out / ".peer.tmp"
            staging.write_text("competing update\n")
            os.replace(staging, self.page)
            raise OSError("output folder cannot be named")

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  removing_effective), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        # The competing page stays; the previous page
        # survives under a backup name the error
        # truthfully names.
        self.assertEqual(self.page.read_text(),
                         "competing update\n")
        kept = [name for name in os.listdir(out)
                if name.startswith(".bak-")
                and (out / name).read_text() == "previous page\n"]
        self.assertEqual(len(kept), 1, os.listdir(out))
        self.assertIn(kept[0], buf.getvalue())

    def test_superseded_restage_files_are_cleaned_before_return(self):
        # The descriptor link fails twice and then
        # succeeds: every restage file the loop
        # minted is retired, not only the latest.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_link_fd = module._link_fd_into
        attempts = []

        def flaky_link_fd(fd, page_name, dir_fd, expected_id):
            # Count only publication attempts: the
            # record write also links from its
            # descriptor now.
            if page_name == "eia-audit.md":
                attempts.append(True)
                if len(attempts) < 3:
                    return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  flaky_link_fd), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(len(attempts), 3)
        self.assertEqual(code, 0, buf.getvalue())
        leftovers = [n for n in os.listdir(self.root / "audit-page")
                     if n.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

    def test_captured_page_kept_when_backup_name_is_lost(self):
        # Publication fails after capture and a peer
        # replaced the backup name: the captured
        # entry is the previous page's last name and
        # must survive the rollback.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_open = os.open
        replaced = []

        def replacing_open(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if str(path).startswith(".bak-") and not replaced:
                # The backup descriptor is bound; now a
                # peer replaces the backup name, so the
                # name no longer preserves the page.
                replaced.append(True)
                os.unlink(path, dir_fd=dir_fd)
                peer = os.open(path, os.O_CREAT | os.O_WRONLY,
                               0o600, dir_fd=dir_fd)
                os.write(peer, b"peer page\n")
                os.close(peer)
            return fd

        competed = []
        real_exchange = module._rename_exchange

        def competing_exchange(dir_fd, name_a, name_b):
            if not competed:
                # A peer installs its page at the
                # destination in the commit instant,
                # so publication must preserve it
                # instead of overwriting it.
                competed.append(True)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                peer = os.open("eia-audit.md",
                               os.O_CREAT | os.O_WRONLY,
                               0o600, dir_fd=dir_fd)
                os.write(peer, b"competing page\n")
                os.close(peer)
            return real_exchange(dir_fd, name_a, name_b)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  competing_exchange), \
                mock.patch.object(os, "open", replacing_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(replaced)
        self.assertTrue(competed)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "competing page\n")
        survivors = []
        for name in os.listdir(self.root / "audit-page"):
            path = self.root / "audit-page" / name
            if path.is_file() and \
                    path.read_text() == "previous page\n":
                survivors.append(name)
        self.assertTrue(survivors, os.listdir(self.root / "audit-page"))


    def test_format_only_registry_does_not_authorize_sweep_deletion(self):
        # A registry that merely parses as records is
        # workspace content, not provenance: it must
        # not authorize deleting a scratch-shaped
        # file it names, even at the matching
        # identity. Only a registry carrying the
        # header this tool writes at creation does.
        (self.root / "audit-page").mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        out = self.root / "audit-page"
        victim = out / f".tmp-{tag}-abcdef012345.tmp"
        victim.write_text("another audit's evidence\n")
        st = victim.stat()
        (out / f".own-{tag}.tmp").write_text(
            f"{victim.name} {st.st_dev} {st.st_ino}\n")
        registry_bytes = (out / f".own-{tag}.tmp").read_bytes()
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(victim.read_text(),
                         "another audit's evidence\n")
        # The headerless registry is left untouched:
        # no header is written over its records, so
        # a second run still cannot treat the same
        # record as deletion authority.
        self.assertEqual((out / f".own-{tag}.tmp").read_bytes(),
                         registry_bytes)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual(victim.read_text(),
                         "another audit's evidence\n")
        self.assertEqual((out / f".own-{tag}.tmp").read_bytes(),
                         registry_bytes)

    def test_backup_substitute_survives_precommit_cleanup(self):
        # A substitute planted at the backup name
        # makes backup validation fail before any
        # publication: the failure cleanup must not
        # unlink the substitute just because the
        # canonical name still holds the old page.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link = os.link
        planted = []

        def substituting_link(src, dst, **kwargs):
            if str(dst).startswith(".bak-") and not planted:
                planted.append(str(dst))
                fd = os.open(dst, os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=kwargs["dst_dir_fd"])
                os.write(fd, b"substitute\n")
                os.close(fd)
                return
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(os, "link", substituting_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(planted)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "previous page\n")
        self.assertEqual(
            (self.root / "audit-page" / planted[0]).read_text(),
            "substitute\n")

    def test_retain_backup_name_never_unlinks_rejected_name(self):
        # The backup inode has lost every name, so
        # retention copies it; the copy's exclusive
        # creation is rejected because another entry
        # holds the name. That entry is not this
        # call's to unlink.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        previous = out / "previous.bin"
        previous.write_text("previous page\n")
        backup_fd = os.open(previous, os.O_RDONLY)
        backup_id = (previous.stat().st_dev,
                     previous.stat().st_ino)
        previous.unlink()
        dir_fd = os.open(out, os.O_RDONLY)
        real_open = os.open
        planted = []

        def rejecting_open(path, flags, mode=0o777, *, dir_fd=None):
            if str(path).startswith(".bak-") and \
                    flags & os.O_EXCL and not planted:
                planted.append(str(path))
                fd = real_open(path, os.O_CREAT | os.O_WRONLY,
                               0o600, dir_fd=dir_fd)
                os.write(fd, b"occupant\n")
                os.close(fd)
                raise FileExistsError(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        from unittest import mock
        try:
            with mock.patch.object(os, "open", rejecting_open):
                retained, retained_id = module._retain_backup_name(
                    dir_fd, backup_fd, backup_id, "tagtag12")
        finally:
            os.close(dir_fd)
            os.close(backup_fd)
        self.assertTrue(planted)
        self.assertIsNone(retained)
        self.assertIsNone(retained_id)
        self.assertEqual((out / planted[0]).read_text(),
                         "occupant\n")

    def test_oversized_registry_is_declined_not_truncated(self):
        # A registry larger than the read bound is
        # declined whole: its first megabyte must
        # not be treated as the complete record.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        registry = out / f".own-{tag}.tmp"
        registry.write_text(
            f"# audit-page registry {tag}\n"
            f".tmp-{tag}-abcdef012345.tmp 1 2\n" + "x" * 1100000)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertEqual(module._registry_read(dir_fd, tag), {})
            fd, registry_id = module._registry_open_owned(
                dir_fd, tag)
            self.assertIsNone(fd)
            self.assertIsNone(registry_id)
        finally:
            os.close(dir_fd)
        self.assertTrue(registry.read_text().endswith("x" * 100))

    def test_kept_note_does_not_name_a_replaced_retained_copy(self):
        # Rollback retains a hash-verified copy of
        # the previous page, but the retained name
        # is replaced before the note is written:
        # the note must not claim the previous page
        # is kept there.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        previous = out / "previous.bin"
        previous.write_text("previous page\n")
        backup_fd = os.open(previous, os.O_RDONLY)
        backup_id = (previous.stat().st_dev,
                     previous.stat().st_ino)
        previous.unlink()
        dir_fd = os.open(out, os.O_RDONLY)
        real_retain = module._retain_backup_name
        replaced = []

        def replacing_retain(dir_fd_, fd_, id_, tag_):
            name, kept_id = real_retain(dir_fd_, fd_, id_, tag_)
            if name is not None:
                replaced.append(name)
                os.unlink(name, dir_fd=dir_fd_)
                fd = os.open(name, os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd_)
                os.write(fd, b"replacement\n")
                os.close(fd)
            return name, kept_id

        from unittest import mock
        try:
            with mock.patch.object(module, "_retain_backup_name",
                                   replacing_retain):
                note = module._rollback_publication(
                    dir_fd, "eia-audit.md", None, ".bak-lost.tmp",
                    backup_id, backup_fd)
        finally:
            os.close(dir_fd)
        self.assertTrue(replaced)
        self.assertNotIn(replaced[0], note)
        self.assertIn("could not be kept", note)

    def test_capture_survives_a_failed_retry_attempt(self):
        # Exchange is unavailable, the fallback
        # captures the previous page, the install
        # link fails, a later attempt reports
        # ("failed", None), and restaging then
        # fails: the saved capture must still be
        # restored instead of erased by the later
        # attempt's empty result.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        publishes = []

        def scripted_publish(*args, **kwargs):
            publishes.append(True)
            if len(publishes) == 1:
                return "unavailable", None
            return "failed", None

        real_link_fd = module._link_fd_into

        def failing_install(fd, page_name, dir_fd, expected_id):
            if page_name == "eia-audit.md":
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        real_hash = module._hash_fd
        hashes = []

        def failing_restage_hash(fd):
            # Hash calls: two gate hashes, the staged
            # verification, the first restage, then
            # the second restage — fail only the last.
            hashes.append(True)
            if len(hashes) >= 5:
                return "0" * 64
            return real_hash(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_publish_replacement",
                                  scripted_publish), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_install), \
                mock.patch.object(module, "_hash_fd",
                                  failing_restage_hash), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "previous page\n")

    def test_newer_page_during_swap_back_is_not_displaced(self):
        # A competing update is exchanged out, and a
        # newer page takes the canonical name while
        # the competing entry is being put back:
        # the newer page stays, the competing entry
        # is retained by name, and the previous
        # page survives under its backup.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        competed = []

        def competing_exchange(dir_fd, name_a, name_b):
            if not competed:
                competed.append(True)
                staging = self.root / "audit-page" / ".peer.tmp"
                staging.write_text("competing update\n")
                os.replace(staging, self.page)
            return real_exchange(dir_fd, name_a, name_b)

        real_link_fd = module._link_fd_into
        installed = []

        def newer_install(fd, page_name, dir_fd, expected_id):
            if page_name == "eia-audit.md" and not installed:
                installed.append(True)
                newer = os.open(page_name,
                                os.O_CREAT | os.O_WRONLY,
                                0o600, dir_fd=dir_fd)
                os.write(newer, b"newer page\n")
                os.close(newer)
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  competing_exchange), \
                mock.patch.object(module, "_link_fd_into",
                                  newer_install), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(installed)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "newer page\n")
        match = re.search(r"competing entry is kept as (\S+)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        kept = self.root / "audit-page" / match.group(1)
        self.assertEqual(kept.read_text(), "competing update\n")
        survivors = [name for name in
                     os.listdir(self.root / "audit-page")
                     if (self.root / "audit-page" / name).is_file()
                     and (self.root / "audit-page" / name)
                     .read_text() == "previous page\n"]
        self.assertTrue(survivors,
                        os.listdir(self.root / "audit-page"))

    def test_foreign_moved_retains_previous_when_backup_lost(self):
        # The exchange displaces a competing entry,
        # a second writer takes the destination,
        # and the backup name is removed in the same
        # window: the previous page must be retained
        # from its recovery descriptor and named
        # truthfully, not lost with the descriptor.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        displaced = []
        out = self.root / "audit-page"

        def displacing_exchange(dir_fd, name_a, name_b):
            if not displaced:
                displaced.append(True)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md",
                             os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd)
                os.write(fd, b"competing entry\n")
                os.close(fd)
                result = real_exchange(dir_fd, name_a, name_b)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md",
                             os.O_CREAT | os.O_WRONLY,
                             0o600, dir_fd=dir_fd)
                os.write(fd, b"second writer\n")
                os.close(fd)
                for name in os.listdir(out):
                    if name.startswith(".bak-"):
                        os.unlink(out / name)
                return result
            return real_exchange(dir_fd, name_a, name_b)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  displacing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(displaced)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(self.page.read_text(), "second writer\n")
        match = re.search(
            r"competing entry is kept as (\S+) and "
            r"the previous page as ([^\s\"]+)", buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        self.assertEqual((out / match.group(1)).read_text(),
                         "competing entry\n")
        self.assertEqual((out / match.group(2)).read_text(),
                         "previous page\n")

    def test_competing_directory_during_publish_is_restored(self):
        # A peer installs a directory between the
        # backup and the atomic exchange: the
        # exchange displaces it, and recovery must
        # restore the directory at the canonical
        # path instead of leaving the path absent.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        swapped = []
        exchanged = []

        def directory_exchange(dir_fd, name_a, name_b):
            if not swapped:
                swapped.append(True)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                os.mkdir("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md/marker",
                             os.O_CREAT | os.O_WRONLY, 0o600,
                             dir_fd=dir_fd)
                os.write(fd, b"competing directory\n")
                os.close(fd)
            result = real_exchange(dir_fd, name_a, name_b)
            exchanged.append(result)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  directory_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(swapped)
        self.assertEqual(exchanged, [True])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertTrue(self.page.is_dir(), buf.getvalue())
        self.assertEqual((self.page / "marker").read_text(),
                         "competing directory\n")
        survivors = []
        for name in os.listdir(self.root / "audit-page"):
            path = self.root / "audit-page" / name
            if path.is_file() and \
                    path.read_text() == "previous page\n":
                survivors.append(name)
        self.assertTrue(survivors,
                        os.listdir(self.root / "audit-page"))

    def test_exchange_source_substitution_cannot_install_foreign_bytes(self):
        # A peer replaces the exchange source under
        # its scratch name after the staged page is
        # linked there but before the swap: the
        # substitute must not be exchanged into the
        # canonical path. The run restages under a
        # fresh name and publishes the verified
        # page instead.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link_fd = module._link_fd_into
        substituted = []

        def substituting_link_fd(fd, page_name, dir_fd,
                                 expected_id):
            result = real_link_fd(fd, page_name, dir_fd,
                                  expected_id)
            if result and not substituted and \
                    str(page_name).startswith(".trash-"):
                substituted.append(True)
                os.unlink(page_name, dir_fd=dir_fd)
                peer = os.open(page_name,
                               os.O_CREAT | os.O_WRONLY,
                               0o600, dir_fd=dir_fd)
                os.write(peer, b"substitute bytes\n")
                os.close(peer)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  substituting_link_fd), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(substituted)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("516", self.page.read_text())
        self.assertNotEqual(self.page.read_text(),
                            "substitute bytes\n")

    def test_reported_competing_path_survives_retry_sweep(self):
        # The displaced competing entry already has
        # a second hard link, so a retry sweep that
        # trusted link count alone would delete the
        # recovery path the error reported. The
        # retained entry is an operator recovery
        # file and must survive the rerun.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        displaced = []
        out = self.root / "audit-page"

        def displacing_exchange(dir_fd, name_a, name_b):
            if not displaced:
                displaced.append(True)
                staging = out / ".peer.tmp"
                staging.write_text("competing entry\n")
                os.link(staging, out / "peer-copy.md")
                os.replace(staging, self.page)
                result = real_exchange(dir_fd, name_a, name_b)
                second = out / ".second.tmp"
                second.write_text("second writer\n")
                os.replace(second, self.page)
                return result
            return real_exchange(dir_fd, name_a, name_b)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  displacing_exchange), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(displaced)
        self.assertEqual(code, 4, buf.getvalue())
        match = re.search(r"competing entry is kept as (\S+)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        kept = out / match.group(1)
        self.assertEqual(kept.read_text(), "competing entry\n")
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual(kept.read_text(), "competing entry\n")
        self.assertEqual((out / "peer-copy.md").read_text(),
                         "competing entry\n")

    def test_foreign_exit_reports_failed_retention_truthfully(self):
        # The backup name is lost and retaining the
        # previous page from its descriptor fails:
        # the foreign-exit error must say the page
        # could not be retained instead of naming
        # the missing backup file.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        out = self.root / "audit-page"

        def foreign_publish(dir_fd, staged_fd, staged_id,
                            page_name, backup_id, tag,
                            input_ids=None):
            for name in os.listdir(out):
                if name.startswith(".bak-"):
                    os.unlink(out / name)
            return "foreign", None

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_publish_replacement",
                                  foreign_publish), \
                mock.patch.object(module, "_retain_backup_name",
                                  lambda *a, **k: (None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("could not be retained under a verified name",
                      buf.getvalue())
        self.assertNotIn("kept as .bak-", buf.getvalue())

    def test_backup_unlink_binds_the_inspected_inode(self):
        # The redundant-backup cleanup renames the
        # backup name to a scratch name and unlinks
        # only the verified entry: a substitute
        # planted at the backup name in the window
        # survives at that name.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        backup = out / ".bak-testtag1-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertTrue(module._unlink_backup_if_redundant(
                dir_fd, "eia-audit.md", backup.name, page_id,
                "testtag1"))
            self.assertFalse(backup.exists())
            self.assertEqual(page.read_text(), "previous page\n")
            os.link(page, backup)
            real_noreplace = module._rename_noreplace
            swapped = []

            def swapping_noreplace(dir_fd_, src, dst):
                if not swapped:
                    swapped.append(True)
                    os.unlink(backup)
                    backup.write_text("foreign replacement\n")
                return real_noreplace(dir_fd_, src, dst)

            with mock.patch.object(module, "_rename_noreplace",
                                   swapping_noreplace):
                self.assertFalse(
                    module._unlink_backup_if_redundant(
                        dir_fd, "eia-audit.md", backup.name,
                        page_id, "testtag1"))
            self.assertTrue(swapped)
            self.assertEqual(backup.read_text(),
                             "foreign replacement\n")
            self.assertEqual(page.read_text(), "previous page\n")
        finally:
            os.close(dir_fd)


    def test_retain_fallback_path_survives_retry_sweep(self):
        # When the .bak- hard link cannot be made, the
        # retained entry must not stay under its
        # registered .trash- capture name: with a second
        # hard link on the inode, the retry sweep would
        # delete the very recovery path the error
        # reported. The entry is moved to a .bak- name
        # instead and survives the rerun.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        real_link = os.link
        displaced = []
        out = self.root / "audit-page"

        def displacing_exchange(dir_fd, name_a, name_b):
            if not displaced:
                displaced.append(True)
                staging = out / ".peer.tmp"
                staging.write_text("competing entry\n")
                os.link(staging, out / "peer-copy.md")
                os.replace(staging, self.page)
                result = real_exchange(dir_fd, name_a, name_b)
                second = out / ".second.tmp"
                second.write_text("second writer\n")
                os.replace(second, self.page)
                return result
            return real_exchange(dir_fd, name_a, name_b)

        def failing_retain_link(src, dst, **kwargs):
            if str(src).startswith(".trash-") and \
                    str(dst).startswith(".bak-"):
                raise OSError("link refused")
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  displacing_exchange), \
                mock.patch.object(os, "link", failing_retain_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(displaced)
        self.assertEqual(code, 4, buf.getvalue())
        match = re.search(r"competing entry is kept as (\S+)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        self.assertTrue(match.group(1).startswith(".bak-"),
                        buf.getvalue())
        kept = out / match.group(1)
        self.assertEqual(kept.read_text(), "competing entry\n")
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual(kept.read_text(), "competing entry\n")
        self.assertEqual((out / "peer-copy.md").read_text(),
                         "competing entry\n")

    def test_backup_unlink_swap_at_final_capture_preserves_foreign(self):
        # The scratch entry is swapped after the
        # descriptor verification, at the final
        # capture: the entry verified at the final
        # name is not the backup, so it is restored
        # to the backup name untouched and the
        # cleanup reports failure. Unlinking the
        # name verified earlier would delete the
        # foreign entry instead.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        backup = out / ".bak-testtag1-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        real_noreplace = module._rename_noreplace
        captures = []

        def swapping_noreplace(dir_fd_, src, dst):
            result = real_noreplace(dir_fd_, src, dst)
            if result and str(src).startswith(".trash-") and \
                    str(dst).startswith(".trash-") and \
                    not captures:
                captures.append(True)
                os.unlink(out / dst)
                (out / dst).write_text("foreign swap\n")
            return result

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(module, "_rename_noreplace",
                                   swapping_noreplace):
                self.assertFalse(
                    module._unlink_backup_if_redundant(
                        dir_fd, "eia-audit.md", backup.name,
                        page_id, "testtag1"))
            self.assertTrue(captures)
            self.assertEqual(backup.read_text(),
                             "foreign swap\n")
            self.assertEqual(page.read_text(),
                             "previous page\n")
        finally:
            os.close(dir_fd)

    def test_backup_unlink_recovery_never_replaces_occupant(self):
        # Recovery of a mismatched captured entry must
        # not fall back to a plain rename after an
        # absence check: an entry created at the backup
        # name in that window would be replaced. The
        # captured entry is retained under a .bak-
        # recovery name instead.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        backup = out / ".bak-testtag1-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        real_noreplace = module._rename_noreplace
        real_rename = os.rename
        calls = []
        occupant_created = []

        def staged_noreplace(dir_fd_, src, dst):
            calls.append((src, dst))
            if len(calls) == 1:
                os.unlink(backup)
                backup.write_text("foreign replacement\n")
                return real_noreplace(dir_fd_, src, dst)
            if str(src).startswith(".trash-") and \
                    dst == backup.name:
                # No-replace recovery unavailable.
                return False
            return real_noreplace(dir_fd_, src, dst)

        def occupying_rename(src, dst, **kwargs):
            if dst == backup.name and \
                    str(src).startswith(".trash-"):
                occupant_created.append(True)
                backup.write_text("occupant\n")
            return real_rename(src, dst, **kwargs)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(module, "_rename_noreplace",
                                   staged_noreplace), \
                    mock.patch.object(os, "rename",
                                      occupying_rename):
                self.assertFalse(
                    module._unlink_backup_if_redundant(
                        dir_fd, "eia-audit.md", backup.name,
                        page_id, "testtag1"))
            self.assertEqual(page.read_text(),
                             "previous page\n")
            if occupant_created:
                self.assertEqual(backup.read_text(),
                                 "occupant\n")
            retained = [entry for entry in out.iterdir()
                        if entry.name.startswith(".bak-")
                        and entry.name != backup.name]
            self.assertTrue(
                any(entry.read_text() == "foreign replacement\n"
                    for entry in retained),
                [entry.name for entry in out.iterdir()])
        finally:
            os.close(dir_fd)

    def test_directory_restore_mismatch_leaves_newer_entry(self):
        # The displaced directory is swapped for a
        # substitute directory under its capture name
        # after the restore's identity check, so the
        # rename installs the substitute and the
        # verification stat mismatches. The mismatch
        # does not prove the rename installed the
        # wrong entry — a peer's newer entry at the
        # canonical name looks the same — so the
        # restore must not move the canonical entry
        # back to the capture name: the substitute
        # stays at the canonical name, the displaced
        # directory stays where the peer put it, and
        # the error reports that the competing entry
        # could not be retained under a verified name
        # instead of naming the substitute as it.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        real_noreplace = module._rename_noreplace
        swapped = []
        substituted = []
        out = self.root / "audit-page"

        def directory_exchange(dir_fd, name_a, name_b):
            if not swapped:
                swapped.append(True)
                os.unlink("eia-audit.md", dir_fd=dir_fd)
                os.mkdir("eia-audit.md", dir_fd=dir_fd)
                fd = os.open("eia-audit.md/marker",
                             os.O_CREAT | os.O_WRONLY, 0o600,
                             dir_fd=dir_fd)
                os.write(fd, b"competing directory\n")
                os.close(fd)
            return real_exchange(dir_fd, name_a, name_b)

        def substituting_noreplace(dir_fd, src, dst):
            if not substituted and dst == "eia-audit.md" and \
                    str(src).startswith(".trash-"):
                substituted.append(True)
                os.rename(src, ".peer-dir",
                          src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                os.mkdir(src, dir_fd=dir_fd)
                fd = os.open(f"{src}/marker",
                             os.O_CREAT | os.O_WRONLY, 0o600,
                             dir_fd=dir_fd)
                os.write(fd, b"substitute directory\n")
                os.close(fd)
            return real_noreplace(dir_fd, src, dst)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  directory_exchange), \
                mock.patch.object(module, "_rename_noreplace",
                                  substituting_noreplace), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(substituted)
        self.assertEqual(code, 4, buf.getvalue())
        # The entry at the canonical name is left
        # exactly where it sits: the restore does not
        # move it back to the capture name on a
        # verification mismatch, and the staged page
        # is not linked over it.
        self.assertTrue(self.page.is_dir(), buf.getvalue())
        self.assertEqual((self.page / "marker").read_text(),
                         "substitute directory\n")
        # The displaced competing directory survives
        # where the peer moved it, and the error does
        # not name the substitute as the competing
        # entry's recovery path.
        self.assertEqual(
            (out / ".peer-dir" / "marker").read_text(),
            "competing directory\n")
        self.assertIn(
            "competing entry could not be retained "
            "under a verified name", buf.getvalue())
        survivors = [name for name in os.listdir(out)
                     if (out / name).is_file()
                     and (out / name).read_text()
                     == "previous page\n"]
        self.assertTrue(survivors, os.listdir(out))

    def test_retain_double_failure_path_survives_retry_sweep(self):
        # Both retention operations fail on the first
        # run — the .bak- hard link and the no-replace
        # rename — so the competing entry stays under
        # its registered .trash- capture name. The
        # reported recovery path must still survive
        # the next run's sweep even though the inode
        # has a second hard link.
        import contextlib
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        real_link = os.link
        real_noreplace = module._rename_noreplace
        displaced = []
        out = self.root / "audit-page"

        def displacing_exchange(dir_fd, name_a, name_b):
            if not displaced:
                displaced.append(True)
                staging = out / ".peer.tmp"
                staging.write_text("competing entry\n")
                os.link(staging, out / "peer-copy.md")
                os.replace(staging, self.page)
                result = real_exchange(dir_fd, name_a, name_b)
                second = out / ".second.tmp"
                second.write_text("second writer\n")
                os.replace(second, self.page)
                return result
            return real_exchange(dir_fd, name_a, name_b)

        def failing_retain_link(src, dst, **kwargs):
            if str(src).startswith(".trash-") and \
                    str(dst).startswith(".bak-"):
                raise OSError("link refused")
            return real_link(src, dst, **kwargs)

        def failing_retain_rename(dir_fd, src, dst):
            if str(dst).startswith(".bak-"):
                return False
            return real_noreplace(dir_fd, src, dst)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  displacing_exchange), \
                mock.patch.object(os, "link", failing_retain_link), \
                mock.patch.object(module, "_rename_noreplace",
                                  failing_retain_rename), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(displaced)
        self.assertEqual(code, 4, buf.getvalue())
        match = re.search(r"competing entry is kept as (\S+)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        kept = out / match.group(1)
        self.assertEqual(kept.read_text(), "competing entry\n")
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual(kept.read_text(), "competing entry\n")
        self.assertEqual((out / "peer-copy.md").read_text(),
                         "competing entry\n")

    def test_backup_cleanup_does_not_block_on_fifo_substitute(self):
        # A writerless FIFO substituted at the backup
        # name is captured by the redundant-backup
        # cleanup: identifying it must not block on
        # open while the folder lock is held. The
        # cleanup refuses, and the FIFO is restored
        # to the backup name.
        import stat as stat_module
        import threading
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        backup = out / ".bak-testtag1-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        real_noreplace = module._rename_noreplace
        swapped = []

        def swapping_noreplace(dir_fd_, src, dst):
            if not swapped:
                swapped.append(True)
                os.unlink(backup)
                os.mkfifo(backup)
            return real_noreplace(dir_fd_, src, dst)

        dir_fd = os.open(out, os.O_RDONLY)
        result = []

        def run_cleanup():
            with mock.patch.object(module, "_rename_noreplace",
                                   swapping_noreplace):
                result.append(
                    module._unlink_backup_if_redundant(
                        dir_fd, "eia-audit.md", backup.name,
                        page_id, "testtag1"))

        worker = threading.Thread(target=run_cleanup,
                                  daemon=True)
        try:
            worker.start()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive(),
                             "cleanup blocked on FIFO open")
            self.assertEqual(result, [False])
            self.assertTrue(swapped)
            self.assertTrue(
                stat_module.S_ISFIFO(backup.stat().st_mode))
            self.assertEqual(page.read_text(),
                             "previous page\n")
        finally:
            os.close(dir_fd)

    def test_backup_retirement_defers_removal_to_sweep(self):
        # The redundant-backup cleanup no longer
        # unlinks the name it verified: it retires
        # the verified entry under a registered
        # scratch name, and the next run's sweep
        # removes it after re-proving ownership.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        tag = module._scratch_tag("eia-audit.md")
        backup = out / f".bak-{tag}-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertTrue(module._unlink_backup_if_redundant(
                dir_fd, "eia-audit.md", backup.name, page_id,
                tag))
        finally:
            os.close(dir_fd)
        self.assertFalse(backup.exists())
        retired = [name for name in os.listdir(out)
                   if name.startswith(".trash-")]
        self.assertEqual(len(retired), 1, os.listdir(out))
        self.assertEqual((out / retired[0]).read_text(),
                         "previous page\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertFalse((out / retired[0]).exists(),
                         os.listdir(out))

    def test_backup_retire_swap_preserves_foreign(self):
        # The verified final entry is swapped for a
        # foreign entry at the retirement rename:
        # the foreign entry is restored to the
        # backup name, never deleted, and the
        # cleanup reports failure instead of a
        # verified removal.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        backup = out / ".bak-testtag1-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        real_noreplace = module._rename_noreplace
        captures = []

        def swapping_noreplace(dir_fd_, src, dst):
            if str(src).startswith(".trash-") and \
                    str(dst).startswith(".trash-"):
                captures.append((src, dst))
                if len(captures) == 2:
                    # The retirement rename: swap the
                    # verified entry for a foreign one
                    # before the rename runs.
                    os.unlink(out / src)
                    (out / src).write_text("foreign swap\n")
            return real_noreplace(dir_fd_, src, dst)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(module, "_rename_noreplace",
                                   swapping_noreplace):
                self.assertFalse(
                    module._unlink_backup_if_redundant(
                        dir_fd, "eia-audit.md", backup.name,
                        page_id, "testtag1"))
            self.assertEqual(len(captures), 2)
            self.assertEqual(backup.read_text(),
                             "foreign swap\n")
            self.assertEqual(page.read_text(),
                             "previous page\n")
        finally:
            os.close(dir_fd)

    def test_foreign_previous_page_backup_is_retained(self):
        # The canonical name holds another
        # workflow's file, not this tool's previous
        # draft: a successful render retains its
        # backup under a .bak- recovery name and
        # names it in the receipt. Replacing this
        # tool's own draft retires the backup as
        # before.
        (self.root / "audit-page").mkdir()
        self.page.write_text("another workflow's evidence\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        receipt = json.loads(result.stdout)
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertTrue(kept.name.startswith(".bak-"),
                        receipt)
        self.assertEqual(kept.read_text(),
                         "another workflow's evidence\n")
        self.assertIn("516", self.page.read_text())
        rendered = self.page.read_bytes()
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("previous_page_backup", receipt)
        kept_second = Path(receipt["previous_page_backup"])
        self.assertEqual(kept_second.read_bytes(), rendered)
        backups = [name for name in
                   os.listdir(self.root / "audit-page")
                   if name.startswith(".bak-")]
        self.assertEqual(sorted(backups),
                         sorted([kept.name, kept_second.name]))

    def test_edited_own_draft_backup_is_retained(self):
        # Retirement binds to the publication record,
        # not Markdown structure: a draft this tool
        # published and a person then edited keeps
        # its backup (named in the receipt), while
        # the next unchanged draft retires as before.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        edited = self.page.read_text().replace(
            "\n\n## Method\n",
            "\n\n## Method\n\nOperator correction.\n", 1)
        self.assertIn("Operator correction.", edited)
        self.page.write_text(edited)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_text(), edited)
        rendered = self.page.read_bytes()
        third = self.run_tool("eia-audit")
        self.assertEqual(third.returncode, 0,
                         third.stdout + third.stderr)
        receipt = json.loads(third.stdout)
        self.assertIn("previous_page_backup", receipt)
        kept_third = Path(receipt["previous_page_backup"])
        self.assertEqual(kept_third.read_bytes(), rendered)
        backups = [name for name in
                   os.listdir(self.root / "audit-page")
                   if name.startswith(".bak-")]
        self.assertEqual(sorted(backups),
                         sorted([kept.name, kept_third.name]))

    def test_foreign_success_recovers_previous_from_descriptor(self):
        # Retention of a foreign previous page fails
        # after its backup name is removed: the run
        # recovers the previous page through the
        # bound recovery descriptor and still reports
        # success with a verified backup named.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("another workflow's evidence\n")
        module = self._load_module()
        out = self.root / "audit-page"

        def removing_retain(dir_fd, captured_name, tag,
                            input_ids=None, expected_id=None):
            for name in os.listdir(out):
                if name.startswith(".bak-"):
                    os.unlink(out / name)
            return None

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retain_captured",
                                  removing_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_text(),
                         "another workflow's evidence\n")

    def test_foreign_success_without_retained_backup_errors(self):
        # When neither retention nor descriptor
        # recovery can keep a foreign previous page
        # under a verified name, the run reports a
        # structured error instead of a success
        # receipt that silently drops it; the new
        # page stays published.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("another workflow's evidence\n")
        module = self._load_module()
        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retain_captured",
                                  return_value=None), \
                mock.patch.object(
                    module, "_previous_page_recovery",
                    return_value=(None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("could not be retained under a "
                      "verified name", buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertIn("516", self.page.read_text())

    def test_retain_captured_reports_only_displaced_entry(self):
        # Retention binds to the displaced entry's
        # identity: a substitute installed under the
        # capture name afterwards is preserved where
        # it sits and never reported as the displaced
        # entry's recovery path.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        capture.write_text("displaced entry\n")
        displaced_id = (capture.stat().st_dev,
                        capture.stat().st_ino)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            retained = module._retain_captured(
                dir_fd, capture.name, tag,
                expected_id=displaced_id)
            self.assertIsNotNone(retained)
            self.assertEqual((out / retained).read_text(),
                             "displaced entry\n")
            capture.write_text("substitute entry\n")
            self.assertIsNone(module._retain_captured(
                dir_fd, capture.name, tag,
                expected_id=displaced_id))
            self.assertEqual(capture.read_text(),
                             "substitute entry\n")
        finally:
            os.close(dir_fd)

    def test_retain_fallback_requires_verified_registry_drop(self):
        # Both retention operations fail and the
        # registry rewrite cannot remove the sweep
        # record: the capture name is not reported as
        # retained, because the next sweep could
        # still delete it. With the record verified
        # gone, the same fallback reports the name.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        capture.write_text("competing entry\n")
        capture_id = (capture.stat().st_dev,
                      capture.stat().st_ino)
        self.plant_registry(out, tag, [capture.name])
        real_link = os.link

        def failing_link(src, dst, **kwargs):
            if str(dst).startswith(".bak-"):
                raise OSError("link refused")
            return real_link(src, dst, **kwargs)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(os, "link", failing_link), \
                    mock.patch.object(
                        module, "_rename_noreplace",
                        return_value=False), \
                    mock.patch.object(
                        module, "_registry_rewrite",
                        return_value=None):
                self.assertIsNone(module._retain_captured(
                    dir_fd, capture.name, tag,
                    expected_id=capture_id))
            with mock.patch.object(os, "link", failing_link), \
                    mock.patch.object(
                        module, "_rename_noreplace",
                        return_value=False):
                self.assertEqual(
                    module._retain_captured(
                        dir_fd, capture.name, tag,
                        expected_id=capture_id),
                    capture.name)
        finally:
            os.close(dir_fd)

    def test_backup_retire_swap_at_capture_preserves_foreign(self):
        # Own-draft backup retirement captures the
        # backup name before unlinking: a foreign
        # entry swapped in at the capture is put back
        # under the backup name, never deleted, and
        # retirement reports failure.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_text("previous page\n")
        tag = module._scratch_tag("eia-audit.md")
        backup = out / f".bak-{tag}-abcdef012345.tmp"
        os.link(page, backup)
        page_id = (page.stat().st_dev, page.stat().st_ino)
        real_noreplace = module._rename_noreplace
        swapped = []

        def swapping_noreplace(dir_fd, src, dst):
            if not swapped and src == backup.name:
                swapped.append(True)
                os.unlink(out / src)
                (out / src).write_text("foreign swap\n")
            return real_noreplace(dir_fd, src, dst)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertTrue(module._retire_backup_name(
                dir_fd, backup.name, page_id, tag))
            self.assertFalse(backup.exists())
            os.link(page, backup)
            with mock.patch.object(module, "_rename_noreplace",
                                   swapping_noreplace):
                self.assertFalse(module._retire_backup_name(
                    dir_fd, backup.name, page_id, tag))
            self.assertEqual(backup.read_text(),
                             "foreign swap\n")
            self.assertEqual(page.read_text(),
                             "previous page\n")
        finally:
            os.close(dir_fd)

    def test_receipt_paths_share_one_resolution(self):
        # The folder is renamed during backup
        # retention: the receipt's page and
        # previous_page_backup paths come from one
        # resolution after retention, so both name
        # the folder's new pathname.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("another workflow's evidence\n")
        module = self._load_module()
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        real_retain = module._retain_captured
        renamed = []

        def renaming_retain(dir_fd, captured_name, tag,
                            input_ids=None, expected_id=None):
            if not renamed:
                renamed.append(True)
                out.rename(moved)
            return real_retain(dir_fd, captured_name, tag,
                               input_ids, expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retain_captured",
                                  renaming_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertEqual(
            receipt["page"],
            str((moved / "eia-audit.md").resolve()))
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.parent, moved.resolve())
        self.assertEqual(kept.read_text(),
                         "another workflow's evidence\n")

    def test_interrupted_fallback_previous_page_is_restored(self):
        # A run interrupted inside the capture-and-link
        # fallback leaves the canonical name absent
        # with the previous page captured under a
        # registered .trash- name (and its backup
        # link). The next run carries the
        # record-verified capture as the previous
        # page without reinstating it at the
        # canonical name (CR25: an empty slot cannot
        # distinguish an interrupted fallback from a
        # deliberate withdrawal): when publication
        # then fails, the slot stays absent and the
        # capture survives; a successful run
        # publishes into the slot and retires the
        # capture. With the record no longer
        # matching, the captured page is not carried
        # and its backup link survives.
        import contextlib
        import io
        from unittest import mock
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        module = self._load_module()
        out = self.root / "audit-page"
        tag = module._scratch_tag("eia-audit.md")
        published = self.page.read_bytes()
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        backup = out / f".bak-{tag}-abcdef012345.tmp"

        def seed_interrupted():
            os.rename(self.page, capture)
            if backup.exists():
                backup.unlink()
            os.link(capture, backup)
            capture_id = (capture.stat().st_dev,
                          capture.stat().st_ino)
            self.plant_registry(out, tag, [capture.name])

        def run_with_failing_links():
            with mock.patch.dict(
                    os.environ,
                    {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                    mock.patch.object(
                        module, "_link_fd_into",
                        return_value=False), \
                    contextlib.redirect_stdout(
                        io.StringIO()) as buf:
                return module.main(["run.py", "eia-audit"]), \
                    buf.getvalue()

        seed_interrupted()
        code, out_text = run_with_failing_links()
        self.assertEqual(code, 4, out_text)
        self.assertFalse(self.page.exists())
        self.assertEqual(capture.read_bytes(), published)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("previous_page_backup", receipt)
        self.assertEqual(
            Path(receipt["previous_page_backup"]).read_bytes(),
            published)
        self.assertEqual(self.page.read_bytes(), published)
        self.assertFalse(capture.exists())
        # Record mismatch: the captured page is not
        # restored as this tool's own draft.
        seed_interrupted()
        (out / f".audit-page-published-{tag}").write_text(
            f"# audit-page published {tag}\n"
            + "0" * 64 + "\n")
        code, out_text = run_with_failing_links()
        self.assertEqual(code, 4, out_text)
        self.assertFalse(self.page.exists())
        self.assertEqual(backup.read_bytes(), published)
        third = self.run_tool("eia-audit")
        self.assertEqual(third.returncode, 0,
                         third.stdout + third.stderr)
        self.assertEqual(self.page.read_bytes(), published)

    def test_registry_drop_fails_when_registry_unreadable(self):
        # CR21: an unreadable registry must not prove a
        # record is gone. A directory at the registry
        # pathname opens but is not a regular file, so
        # absence cannot be confirmed and the drop must
        # report failure instead of claiming the record
        # is gone.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        (out / f".own-{tag}.tmp").mkdir()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertFalse(module._registry_drop(
                dir_fd, tag, f".trash-{tag}-0123456789ab.tmp"))
            entries, confirmed = \
                module._registry_read_confirmed(
                    dir_fd, tag, sweep=True)
            self.assertFalse(confirmed)
            self.assertEqual(entries, {})
        finally:
            os.close(dir_fd)

    def test_registry_drop_confirms_missing_registry(self):
        # A missing registry is confirmed absence: the
        # drop succeeds and the read is confirmed.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertTrue(module._registry_drop(
                dir_fd, tag, f".trash-{tag}-0123456789ab.tmp"))
            entries, confirmed = \
                module._registry_read_confirmed(
                    dir_fd, tag, sweep=True)
            self.assertTrue(confirmed)
            self.assertEqual(entries, {})
        finally:
            os.close(dir_fd)

    def test_published_record_write_leaves_evidence_unchanged(self):
        # CR21: a publication record that is itself
        # verified evidence must not be rewritten.
        # CR26: prove it with a genuine record this
        # tool wrote — a header-only fixture is
        # rejected by the ownership guard whether
        # or not the evidence guard exists, so it
        # cannot show the evidence guard working.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = out / f".audit-page-published-{tag}"
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._published_record_write(
                dir_fd, tag, "b" * 64, input_ids=set())
            genuine = record.read_text()
            self.assertEqual(
                module._published_record_read(dir_fd, tag),
                "b" * 64)
            st = record.stat()
            module._published_record_write(
                dir_fd, tag, "c" * 64,
                input_ids={(st.st_dev, st.st_ino)})
            self.assertEqual(record.read_text(), genuine)
            # Without the record's inode in the
            # evidence set the same update lands
            # and the recorded digest changes.
            module._published_record_write(
                dir_fd, tag, "c" * 64, input_ids=set())
            self.assertNotEqual(record.read_text(), genuine)
            self.assertEqual(
                module._published_record_read(dir_fd, tag),
                "c" * 64)
        finally:
            os.close(dir_fd)

    def test_a_key_close_failure_makes_the_key_unavailable(self):
        # CR26: a close failure on the existing-key
        # read path must report the key unavailable,
        # like the creation path, instead of
        # returning the decoded key: the record
        # read then trusts nothing and the record
        # write updates nothing.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = out / f".audit-page-published-{tag}"
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertIsNotNone(
                module._record_key(create=True))
            module._published_record_write(
                dir_fd, tag, "b" * 64, input_ids=set())
            genuine = record.read_text()
            real_close = os.close

            def flaky_close(fd):
                real_close(fd)
                raise OSError("close failed")

            with mock.patch.object(os, "close", flaky_close):
                self.assertIsNone(
                    module._record_key(create=False))
                self.assertIsNone(
                    module._published_record_read(
                        dir_fd, tag))
                module._published_record_write(
                    dir_fd, tag, "c" * 64, input_ids=set())
            self.assertEqual(record.read_text(), genuine)
        finally:
            os.close(dir_fd)

    def test_a_partial_record_write_preserves_the_valid_record(self):
        # CR26: the replacement record is written
        # and verified before it is installed, so
        # a write fault mid-replacement leaves the
        # previous valid record intact (and no
        # temporary litter), and a later write
        # still updates it.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = out / f".audit-page-published-{tag}"
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._published_record_write(
                dir_fd, tag, "b" * 64, input_ids=set())
            genuine = record.read_text()
            real_write = os.write
            calls = []

            def short_then_failing_write(fd, data):
                calls.append(True)
                if len(calls) == 1:
                    return real_write(fd, data[:10])
                raise OSError("write limit")

            with mock.patch.object(
                    os, "write", short_then_failing_write):
                module._published_record_write(
                    dir_fd, tag, "c" * 64, input_ids=set())
            self.assertEqual(record.read_text(), genuine)
            self.assertEqual(
                module._published_record_read(dir_fd, tag),
                "b" * 64)
            self.assertEqual(
                [name for name in os.listdir(out)
                 if ".tmp-" in name], [])
            module._published_record_write(
                dir_fd, tag, "c" * 64, input_ids=set())
            self.assertEqual(
                module._published_record_read(dir_fd, tag),
                "c" * 64)
        finally:
            os.close(dir_fd)

    def test_a_record_from_another_workspace_proves_nothing(self):
        # CR26 architecture: the record binds to
        # the workspace it was published in. The
        # same authentic record bytes in another
        # output directory prove nothing there,
        # and the write side leaves that foreign
        # record exactly as it sits.
        module = self._load_module()
        out_a = self.root / "audit-page"
        out_b = self.root / "other-audit-page"
        out_a.mkdir()
        out_b.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record_a = out_a / f".audit-page-published-{tag}"
        record_b = out_b / f".audit-page-published-{tag}"
        fd_a = os.open(out_a, os.O_RDONLY)
        fd_b = os.open(out_b, os.O_RDONLY)
        try:
            module._published_record_write(
                fd_a, tag, "b" * 64, input_ids=set())
            self.assertEqual(
                module._published_record_read(fd_a, tag),
                "b" * 64)
            carried = record_a.read_text()
            record_b.write_text(carried)
            self.assertIsNone(
                module._published_record_read(fd_b, tag))
            module._published_record_write(
                fd_b, tag, "c" * 64, input_ids=set())
            self.assertEqual(record_b.read_text(), carried)
        finally:
            os.close(fd_a)
            os.close(fd_b)

    def test_rollback_keeps_a_withdrawn_draft_out_of_the_slot(self):
        # CR26: when the canonical slot was empty
        # at publication start and the backup is a
        # recovered capture, rollback removes only
        # the failed page and leaves the draft
        # under its capture name; with a page
        # present at the start, rollback restores
        # it as before.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        page = out / "eia-audit.md"
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        capture.write_text("withdrawn draft\n")
        capture_id = (capture.stat().st_dev,
                      capture.stat().st_ino)
        page.write_text("failed page\n")
        page_id = (page.stat().st_dev, page.stat().st_ino)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            backup_fd = os.open(
                capture.name, os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=dir_fd)
            note = module._rollback_publication(
                dir_fd, page.name, page_id, capture.name,
                capture_id, backup_fd, input_ids=set(),
                restore_previous=False)
            self.assertFalse(page.exists())
            self.assertEqual(capture.read_text(),
                             "withdrawn draft\n")
            self.assertIn("not reinstated", note)
            page.write_text("failed page\n")
            page_id = (page.stat().st_dev,
                       page.stat().st_ino)
            backup_fd = os.open(
                capture.name, os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=dir_fd)
            note = module._rollback_publication(
                dir_fd, page.name, page_id, capture.name,
                capture_id, backup_fd, input_ids=set(),
                restore_previous=True)
            self.assertEqual(page.read_text(),
                             "withdrawn draft\n")
            self.assertIn("restored", note)
        finally:
            os.close(dir_fd)

    def test_recovery_carries_the_verified_identity(self):
        # CR26: recovery returns the identity it
        # verified — the backup inode for a named
        # backup, the copy's own identity for a
        # descriptor copy — so receipt checks
        # compare against that identity instead of
        # adopting a later stat.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        backup = out / f".bak-{tag}-abcdef012345.tmp"
        backup.write_text("previous page\n")
        backup_id = (backup.stat().st_dev,
                     backup.stat().st_ino)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            name, verified_id = module._previous_page_recovery(
                dir_fd, backup.name, backup_id, None, tag)
            self.assertEqual(name, backup.name)
            self.assertEqual(verified_id, backup_id)
            # The inode loses every name: recovery
            # copies from the descriptor and the
            # verified identity is the copy's.
            backup_fd = os.open(
                backup.name, os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=dir_fd)
            try:
                backup.unlink()
                name, verified_id = \
                    module._previous_page_recovery(
                        dir_fd, backup.name, backup_id,
                        backup_fd, tag)
            finally:
                os.close(backup_fd)
            self.assertIsNotNone(name)
            self.assertNotEqual(verified_id, backup_id)
            kept = out / name
            self.assertEqual(
                (kept.stat().st_dev, kept.stat().st_ino),
                verified_id)
            self.assertEqual(kept.read_text(),
                             "previous page\n")
        finally:
            os.close(dir_fd)

    def test_scratch_tag_is_full_publication_identity(self):
        # CR21 architecture: recovery state is keyed by
        # the full page-name digest, so two page names
        # in one directory cannot share it.
        module = self._load_module()
        tag = module._scratch_tag("eia-audit.md")
        self.assertEqual(len(tag), 64)
        self.assertEqual(
            tag, hashlib.sha256(b"eia-audit.md").hexdigest())
        self.assertNotEqual(
            tag, module._scratch_tag("other-audit.md"))

    def test_recovery_name_not_reported_while_sweep_record_stands(self):
        # CR21: a registered .trash- capture must not
        # be reported as the recovery path while its
        # sweep record cannot be dropped (here the
        # registry pathname holds a directory, so the
        # drop is unconfirmed).
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        capture = out / f".trash-{tag}-0123456789ab.tmp"
        capture.write_text("previous page\n")
        st = capture.stat()
        (out / f".own-{tag}.tmp").mkdir()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            result = module._previous_page_recovery_name(
                dir_fd, None, (st.st_dev, st.st_ino), None,
                tag, captured_name=capture.name)
            self.assertNotEqual(result, capture.name)
            self.assertTrue(capture.exists())
        finally:
            os.close(dir_fd)

    def test_retire_rechecks_bytes_after_inplace_edit(self):
        # CR21: an in-place edit after verification
        # changes the bytes behind the hard link
        # without changing the inode; retirement must
        # re-check the digest and preserve the edited
        # version instead of retiring it.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        backup = out / f".bak-{tag}-0123456789ab.tmp"
        backup.write_bytes(published)
        st = backup.stat()
        digest = hashlib.sha256(published).hexdigest()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            # Bytes edited in place: same inode, new bytes.
            backup.write_text("edited draft\n")
            self.assertFalse(module._retire_backup_name(
                dir_fd, backup.name, (st.st_dev, st.st_ino),
                tag, expected_digest=digest))
            self.assertEqual(backup.read_text(), "edited draft\n")
            # Unedited bytes retire normally.
            backup.write_bytes(published)
            self.assertTrue(module._retire_backup_name(
                dir_fd, backup.name, (st.st_dev, st.st_ino),
                tag, expected_digest=digest))
            self.assertFalse(backup.exists())
        finally:
            os.close(dir_fd)

    def test_previous_page_verdict_distinguishes_unconfirmed(self):
        # CR21: a missing publication record confirms
        # no mismatch (None), while bytes without the
        # own-draft structure are a confirmed mismatch.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        page = out / "captured.md"
        page.write_text("foreign bytes\n")
        dir_fd = os.open(out, os.O_RDONLY)
        fd = os.open(page, os.O_RDONLY)
        try:
            self.assertIs(
                module._previous_page_verdict(fd, dir_fd, tag),
                False)
        finally:
            os.close(fd)
            os.close(dir_fd)

    def test_rollback_keeps_extra_capture_as_recovery_name(self):
        # CR21: when rollback cannot retain the
        # previous page under the backup name, the
        # caller's extra capture name is the recovery
        # path and the note names it.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        capture = out / f".trash-{tag}-0123456789ab.tmp"
        capture.write_text("previous page\n")
        st = capture.stat()
        (out / "eia-audit.md").write_text("peer page\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            note = module._rollback_publication(
                dir_fd, "eia-audit.md", None, None,
                (st.st_dev, st.st_ino), None,
                recovery_name=capture.name)
            self.assertIn(capture.name, note)
            self.assertTrue(capture.exists())
        finally:
            os.close(dir_fd)


    def test_scratch_tag_hashes_filesystem_bytes(self):
        # CR22: a page name whose bytes UTF-8 cannot
        # encode (surrogateescape) must still tag
        # deterministically instead of raising
        # UnicodeEncodeError.
        module = self._load_module()
        name = os.fsdecode(b"eia-\xff.md")
        self.assertEqual(
            module._scratch_tag(name),
            hashlib.sha256(b"eia-\xff.md").hexdigest())

    def test_retire_stat_error_is_not_proof_the_entry_is_gone(self):
        # CR22: only FileNotFoundError proves the
        # captured entry is gone; any other stat
        # failure leaves retirement unconfirmed.
        import errno
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        backup = out / f".bak-{tag}-abcdef012345.tmp"
        backup.write_text("previous page\n")
        st = backup.stat()
        backup_id = (st.st_dev, st.st_ino)
        real_stat = os.stat

        def failing_stat(path, *args, **kwargs):
            if isinstance(path, str) and path.startswith(".trash-"):
                raise OSError(errno.EIO, "injected")
            return real_stat(path, *args, **kwargs)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(os, "stat", failing_stat):
                self.assertFalse(module._retire_backup_name(
                    dir_fd, backup.name, backup_id, tag))
        finally:
            os.close(dir_fd)

    def test_rollback_names_a_capture_only_after_its_sweep_record_drops(self):
        # CR22: a registered .trash- recovery
        # capture is named as the kept previous page
        # only once its sweep record is verified
        # gone; while the record cannot be dropped,
        # the note must not name the capture path.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        capture = out / f".trash-{tag}-0123456789ab.tmp"
        capture.write_text("previous page\n")
        st = capture.stat()
        capture_id = (st.st_dev, st.st_ino)
        (out / "eia-audit.md").write_text("peer page\n")
        self.plant_registry(out, tag, [capture.name])
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            backup_fd = os.open(capture, os.O_RDONLY)
            note = module._rollback_publication(
                dir_fd, "eia-audit.md", None,
                f".bak-{tag}-abcdef012345.tmp", capture_id,
                backup_fd, recovery_name=capture.name)
            self.assertIn(capture.name, note)
            registry = out / f".own-{tag}.tmp"
            self.assertTrue(
                not registry.exists()
                or capture.name not in registry.read_text())
        finally:
            os.close(dir_fd)

    def test_rollback_keeps_an_unprotected_capture_unnamed(self):
        # CR22: when the registry cannot be read, a
        # .trash- capture's record cannot be proven
        # gone, so the rollback note names a
        # retained .bak- path instead of the capture.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        capture = out / f".trash-{tag}-0123456789ab.tmp"
        capture.write_text("previous page\n")
        st = capture.stat()
        capture_id = (st.st_dev, st.st_ino)
        (out / "eia-audit.md").write_text("peer page\n")
        (out / f".own-{tag}.tmp").mkdir()
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            backup_fd = os.open(capture, os.O_RDONLY)
            note = module._rollback_publication(
                dir_fd, "eia-audit.md", None,
                f".bak-{tag}-abcdef012345.tmp", capture_id,
                backup_fd, recovery_name=capture.name)
            self.assertNotIn(capture.name, note)
            self.assertIn(".bak-", note)
            self.assertTrue(capture.exists())
        finally:
            os.close(dir_fd)

    def test_an_in_place_edit_after_commit_gets_no_receipt(self):
        # CR22: a peer edit that keeps the published
        # inode during retention must fail the final
        # check on bytes, not pass on identity: no
        # success receipt, and the peer's bytes are
        # left exactly where they sit.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_write = module._published_record_write

        def editing_write(dir_fd, tag, digest, input_ids=None,
                          page_id=None):
            real_write(dir_fd, tag, digest, input_ids,
                       page_id=page_id)
            fd = os.open("eia-audit.md", os.O_WRONLY | os.O_TRUNC,
                         dir_fd=dir_fd)
            try:
                os.write(fd, b"peer edit\n")
            finally:
                os.close(fd)

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root),
                 "XDG_CONFIG_HOME": str(self.root / "config")}), \
                mock.patch.object(module, "_published_record_write",
                                  editing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertEqual(self.page.read_bytes(), b"peer edit\n")

    def test_an_edit_during_registry_cleanup_gets_no_receipt(self):
        # CR23: registry cleanup runs before the
        # final identity/digest check, so a peer
        # edit landing during cleanup still fails
        # the check: no success receipt, and the
        # peer's bytes are left exactly in place.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_prune = module._registry_prune

        def editing_prune(dir_fd, tag, input_ids=None):
            real_prune(dir_fd, tag, input_ids)
            fd = os.open("eia-audit.md", os.O_WRONLY | os.O_TRUNC,
                         dir_fd=dir_fd)
            try:
                os.write(fd, b"peer edit\n")
            finally:
                os.close(fd)

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root),
                 "XDG_CONFIG_HOME": str(self.root / "config")}), \
                mock.patch.object(module, "_registry_prune",
                                  editing_prune), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertEqual(self.page.read_bytes(), b"peer edit\n")

    def test_a_forged_publication_record_retires_nothing(self):
        # CR22 architecture: a two-line record forged
        # in the shared output folder to match a
        # foreign draft proves nothing without the
        # HMAC key held outside the folder, so the
        # foreign draft's backup is retained.
        from unittest import mock
        with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(self.root / "config")}):
            first = self.run_tool("eia-audit")
            self.assertEqual(first.returncode, 0,
                             first.stdout + first.stderr)
            self.write_summary(summary(
                title="A different audit entirely"))
            second = self.run_tool("eia-audit")
            self.assertEqual(second.returncode, 0,
                             second.stdout + second.stderr)
            foreign = self.page.read_bytes()
            self.write_summary(summary())
            tag = hashlib.sha256(b"eia-audit.md").hexdigest()
            record = (self.root / "audit-page"
                      / f".audit-page-published-{tag}")
            record.write_text(
                f"# audit-page published {tag}\n"
                + hashlib.sha256(foreign).hexdigest() + "\n")
            third = self.run_tool("eia-audit")
            self.assertEqual(third.returncode, 0,
                             third.stdout + third.stderr)
            out = json.loads(third.stdout)
            self.assertIn("previous_page_backup", out)
            kept = Path(out["previous_page_backup"])
            self.assertEqual(kept.read_bytes(), foreign)

    def test_a_genuine_record_still_retires_its_own_predecessor(self):
        # CR22 architecture: the HMAC record this
        # tool itself wrote still verifies, so a
        # genuine predecessor draft retires as
        # before.
        from unittest import mock
        with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(self.root / "config")}):
            first = self.run_tool("eia-audit")
            self.assertEqual(first.returncode, 0,
                             first.stdout + first.stderr)
            predecessor = self.page.read_bytes()
            second = self.run_tool("eia-audit")
            self.assertEqual(second.returncode, 0,
                             second.stdout + second.stderr)
            receipt = json.loads(second.stdout)
            self.assertIn("previous_page_backup", receipt)
            self.assertEqual(
                Path(receipt["previous_page_backup"]).read_bytes(),
                predecessor)


    def test_a_malformed_mac_record_proves_nothing_and_never_crashes(self):
        # CR24: a record whose MAC field is not 64
        # lowercase hex (here non-ASCII) must be
        # rejected before compare_digest, which
        # raises TypeError on non-ASCII str:
        # publication proceeds with a structured
        # result and retains the predecessor. The
        # workspace line is genuine (CR26), so the
        # malformed MAC is the only defect.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = (self.root / "audit-page"
                  / f".audit-page-published-{tag}")
        out_stat = (self.root / "audit-page").stat()
        record.write_bytes(
            f"# audit-page published {tag}\n".encode()
            + hashlib.sha256(self.page.read_bytes()).hexdigest().encode()
            + f"\n{out_stat.st_dev}:{out_stat.st_ino}\n".encode()
            + "é".encode() * 64 + b"\n")
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        out = json.loads(second.stdout)
        self.assertIn("previous_page_backup", out)

    def test_a_fifo_at_the_key_path_does_not_stall_publication(self):
        # CR24: opening the record key must not
        # wait for a FIFO writer: the FIFO counts
        # as an unavailable key, publication still
        # completes, and the predecessor is
        # retained because no record verifies.
        key_dir = Path(self.config.name) / "audit-page"
        key_dir.mkdir(parents=True)
        os.mkfifo(key_dir / "record.key")
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertIn("previous_page_backup",
                      json.loads(second.stdout))

    def test_a_short_key_write_installs_nothing_and_a_retry_succeeds(self):
        # CR24: the key is built in a temporary
        # file and installed only after the
        # complete write: a short write leaves no
        # truncated key at the final name, and a
        # later creation retry still succeeds.
        from unittest import mock
        module = self._load_module()
        real_write = os.write
        state = {"short": True}

        def short_write(fd, data):
            if state["short"]:
                state["short"] = False
                return real_write(fd, data[:10])
            return real_write(fd, data)

        with mock.patch.object(module.os, "write", short_write):
            # First write is short but the loop
            # completes the payload, so creation
            # still succeeds with a whole key.
            key = module._record_key(create=True)
        self.assertIsNotNone(key)
        self.assertEqual(len(key), 32)
        key_path = (Path(self.config.name) / "audit-page"
                    / "record.key")
        self.assertEqual(len(key_path.read_text().strip()), 64)
        leftovers = [p.name for p in key_path.parent.iterdir()
                     if p.name != "record.key"]
        self.assertEqual(leftovers, [])

    def test_a_failed_key_write_leaves_no_key_behind(self):
        # CR24: when the key write fails outright,
        # nothing is installed at the final name
        # and no temporary file remains, so a
        # later run can retry creation.
        from unittest import mock
        module = self._load_module()

        def failing_write(fd, data):
            raise OSError("simulated write failure")

        with mock.patch.object(module.os, "write", failing_write):
            self.assertIsNone(module._record_key(create=True))
        key_dir = Path(self.config.name) / "audit-page"
        self.assertFalse((key_dir / "record.key").exists())
        self.assertEqual(list(key_dir.iterdir()), [])
        self.assertIsNotNone(module._record_key(create=True))

    def test_a_folder_renamed_during_cleanup_is_named_currently(self):
        # CR24: the receipt's directory is
        # resolved after registry cleanup, so a
        # peer rename of the output folder during
        # cleanup is reflected in both receipt
        # paths instead of naming the old folder.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_prune = module._registry_prune
        renamed = self.root / "audit-page-renamed"

        def renaming_prune(dir_fd, tag, input_ids=None):
            real_prune(dir_fd, tag, input_ids)
            (self.root / "audit-page").rename(renamed)

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_prune",
                                  renaming_prune), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        out = json.loads(buf.getvalue())
        self.assertEqual(
            Path(out["page"]).parent, renamed)
        self.assertTrue((renamed / "eia-audit.md").exists())

    def test_a_name_swapped_during_the_final_hash_gets_no_receipt(self):
        # CR24 architecture: the receipt vouches
        # for a path, so after the final hash the
        # canonical name must still name the
        # verified inode. A peer replacing the
        # name while the hash runs gets no
        # success receipt, and its bytes stay.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_hash = module._hash_fd
        real_prune = module._registry_prune
        armed = []

        def arming_prune(dir_fd, tag, input_ids=None):
            real_prune(dir_fd, tag, input_ids)
            armed.append(True)

        def swapping_hash(fd):
            digest = real_hash(fd)
            if armed:
                armed.clear()
                foreign = self.root / "foreign.md"
                foreign.write_bytes(b"foreign page\n")
                os.rename(foreign, self.page)
            return digest

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_prune",
                                  arming_prune), \
                mock.patch.object(module, "_hash_fd",
                                  swapping_hash), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertEqual(self.page.read_bytes(),
                         b"foreign page\n")



    def test_a_failed_key_close_installs_nothing_and_cleans_up(self):
        # CR25: a creation-side close failure (Linux
        # reports delayed I/O errors on close) must
        # not skip temporary-file cleanup or escape
        # as a crash: the key counts as unavailable,
        # nothing is installed, and a retry succeeds.
        from unittest import mock
        module = self._load_module()
        real_close = os.close
        state = {"failed": False}

        def flaky_close(fd):
            if not state["failed"]:
                state["failed"] = True
                real_close(fd)
                raise OSError("simulated close failure")
            return real_close(fd)

        with mock.patch.object(os, "close", flaky_close):
            self.assertIsNone(module._record_key(create=True))
        key_dir = Path(self.config.name) / "audit-page"
        self.assertEqual(list(key_dir.iterdir()), [])
        self.assertIsNotNone(module._record_key(create=True))

    def test_a_header_only_record_occupant_is_never_truncated(self):
        # CR25 architecture: the record write side
        # must prove ownership like the read side.
        # An occupant carrying only this tool's
        # header (here with a forged MAC) is another
        # workflow's file in a shared output folder
        # and is left exactly as it sits; the
        # predecessor is retained instead.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = (self.root / "audit-page"
                  / f".audit-page-published-{tag}")
        forged = (
            f"# audit-page published {tag}\n"
            + hashlib.sha256(b"foreign draft\n").hexdigest()
            + "\n" + "0" * 64 + "\n")
        record.write_text(forged)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertEqual(record.read_text(), forged)
        self.assertIn("previous_page_backup",
                      json.loads(second.stdout))

    def test_a_withdrawn_draft_is_not_reinstated_by_retry_recovery(self):
        # CR25 architecture: an empty canonical slot
        # cannot distinguish an interrupted fallback
        # from a deliberate withdrawal, so retry
        # recovery must not reinstate the draft
        # before the new render commits. A run that
        # fails before its commit leaves the slot
        # empty and the capture in place.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        capture = out / f".trash-{tag}-0123456789ab.tmp"
        os.link(self.page, capture)
        os.link(self.page, out / f".bak-{tag}-0123456789ab.tmp")
        self.plant_registry(out, tag, [capture.name])
        self.page.unlink()

        def failing_add(dir_fd, tag_, name, entry_id,
                        input_ids=None):
            raise OSError("simulated staging failure")

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_add",
                                  failing_add), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertFalse(self.page.exists())
        self.assertTrue(capture.exists())

    def test_a_retained_backup_swapped_during_resolution_is_not_named(self):
        # CR25: the retained backup's identity is
        # rechecked after the receipt folder
        # resolves, not only when resolution fails.
        # A peer replacing the retained name during
        # resolution is never named in the receipt;
        # the previous page is recovered from the
        # still-open backup descriptor instead.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_prune = module._registry_prune
        real_resolve = module._effective_dir_path
        armed = []
        out = self.root / "audit-page"

        def arming_prune(dir_fd, tag, input_ids=None):
            real_prune(dir_fd, tag, input_ids)
            armed.append(True)

        def swapping_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            if armed:
                armed.clear()
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        break
            return resolved

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_prune",
                                  arming_prune), \
                mock.patch.object(module, "_effective_dir_path",
                                  swapping_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), foreign)
        peer_kept = [p for p in out.glob(".bak-*")
                     if p.read_bytes() == b"peer file\n"]
        self.assertEqual(len(peer_kept), 1)
        self.assertNotEqual(kept, peer_kept[0])

    def test_failed_install_names_a_verified_recovery_path(self):
        # CR26: when the recovered capture is
        # removed after the backup descriptor opens
        # and every staged link fails, the error
        # must not name the removed capture: the
        # previous page is retained from the
        # descriptor and the retained name is
        # reported instead.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        published = self.page.read_bytes()
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        os.link(capture, out / f".bak-{tag}-abcdef012345.tmp")
        self.plant_registry(out, tag, [capture.name])
        removed = []

        def removing_links(*args, **kwargs):
            if not removed:
                removed.append(True)
                capture.unlink()
            return False

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  removing_links), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertFalse(self.page.exists())
        self.assertNotIn(capture.name, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        kept_name = error.rsplit("kept as ", 1)[1]
        self.assertTrue(kept_name.startswith(".bak-"))
        self.assertEqual((out / kept_name).read_bytes(),
                         published)

    def test_page_edited_during_late_recovery_fails_the_receipt(self):
        # CR26: late recovery of a moved retained
        # backup runs after the final content
        # check, so the canonical page is
        # re-verified before the receipt: an
        # in-place peer edit during recovery
        # withholds the success receipt.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_prune = module._registry_prune
        real_resolve = module._effective_dir_path
        armed = []
        out = self.root / "audit-page"

        def arming_prune(dir_fd, tag, input_ids=None):
            real_prune(dir_fd, tag, input_ids)
            armed.append(True)

        def swapping_and_editing_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            if armed:
                armed.clear()
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        break
                with open(self.page, "r+b") as handle:
                    handle.write(b"peer edit")
            return resolved

        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_prune",
                                  arming_prune), \
                mock.patch.object(
                    module, "_effective_dir_path",
                    swapping_and_editing_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())

    def test_page_edited_during_backup_recovery_fails_the_receipt(self):
        # An edit landing while the moved retained
        # backup is recovered must still fail the
        # receipt: the recovery wrapper records
        # that it ran, edits the canonical page,
        # and the run withholds success.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_resolve = module._effective_dir_path
        real_recovery = module._previous_page_recovery
        armed = []
        recovery_ran = []
        out = self.root / "audit-page"

        def swapping_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            if not armed:
                armed.append(True)
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        break
            return resolved

        def editing_recovery(*args, **kwargs):
            result = real_recovery(*args, **kwargs)
            recovery_ran.append(True)
            with open(self.page, "r+b") as handle:
                handle.write(b"peer edit")
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  swapping_resolve), \
                mock.patch.object(module, "_previous_page_recovery",
                                  editing_recovery), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(recovery_ran)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertIn(b"peer edit", self.page.read_bytes())

    def test_restage_failure_recovers_the_predecessor(self):
        # A restage creation failure is an install
        # failure even when it raises before any
        # write: with the predecessor recovered
        # into an initially empty slot and its
        # names removed after the backup descriptor
        # is bound, recovery must come from that
        # descriptor — the canonical slot stays
        # empty, a verified recovery file is
        # reported, and the original restage error
        # is preserved. A fixture that leaves the
        # saved capture in place cannot prove
        # this: the handler's capture restore
        # would pass without descriptor recovery.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        published = self.page.read_bytes()
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        second_name = out / f".bak-{tag}-abcdef012345.tmp"
        os.link(capture, second_name)
        self.plant_registry(out, tag, [capture.name])
        real_link = module._link_fd_into
        real_open = os.open
        state = {"removed": False, "raised": False}

        def failing_link(fd, page_name, dir_fd, expected_id):
            if page_name == "eia-audit.md":
                if not state["removed"]:
                    state["removed"] = True
                    capture.unlink()
                    second_name.unlink()
                return False
            return real_link(fd, page_name, dir_fd, expected_id)

        def failing_open(path, flags, mode=0o777, *,
                         dir_fd=None):
            if state["removed"] and not state["raised"] \
                    and isinstance(path, str) \
                    and path.startswith(".tmp-") \
                    and flags & os.O_CREAT:
                state["raised"] = True
                raise OSError("restage boom")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link), \
                mock.patch.object(os, "open", failing_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["raised"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("restage boom", buf.getvalue())
        self.assertFalse(self.page.exists())
        error = json.loads(buf.getvalue())["error"]
        kept_name = error.rsplit("kept as ", 1)[1]
        self.assertEqual((out / kept_name).read_bytes(),
                         published)

    def test_rollback_does_not_reinstate_after_withdrawal(self):
        # The installed entry vanished before
        # rollback: an empty slot cannot prove a
        # peer deletion over a deliberate
        # withdrawal, so the previous page stays
        # under its backup name for an operator.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        backup = out / ".bak-test.tmp"
        backup.write_text("previous page\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            backup_fd = os.open(backup, os.O_RDONLY)
            backup_id = module._stat_id(os.fstat(backup_fd))
            note = module._rollback_publication(
                dir_fd, "eia-audit.md", (0, 0),
                backup.name, backup_id, backup_fd,
                restore_previous=True)
        finally:
            os.close(dir_fd)
        self.assertIn("not reinstated", note)
        self.assertFalse(self.page.exists())
        self.assertEqual(backup.read_text(), "previous page\n")

    def test_record_install_restores_a_swapped_occupant(self):
        # The replacement is installed from its
        # verified descriptor through a capture of
        # the verified occupant, never by name
        # exchange: an occupant swapped in after
        # the ownership check stays at the record
        # path as that exact entry, and a later
        # occupant arriving after the capture frees
        # the slot also stays, with the displaced
        # occupant preserved under a verified name
        # instead of the replacement overwriting
        # either.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        record = out / f".audit-page-published-{tag}"
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertIsNotNone(
                module._record_key(create=True))
            module._published_record_write(
                dir_fd, tag, "b" * 64, input_ids=set())
            genuine = record.read_bytes()
            genuine_keep = out / ".genuine-record"
            os.link(record, genuine_keep)
            real_read = module._read_fd_limited
            foreign = out / ".peer-record"
            foreign.write_text("foreign record\n")
            foreign_id = module._stat_id(os.stat(foreign))
            swapped = []

            def swapping_read(fd, *args, **kwargs):
                if not swapped:
                    try:
                        target = os.readlink(
                            f"/proc/self/fd/{fd}")
                    except OSError:
                        target = ""
                    if ".tmp-" in target:
                        swapped.append(True)
                        os.replace(foreign, record)
                return real_read(fd, *args, **kwargs)

            with mock.patch.object(module, "_read_fd_limited",
                                   swapping_read):
                module._published_record_write(
                    dir_fd, tag, "c" * 64, input_ids=set())
            self.assertTrue(swapped)
            self.assertEqual(record.read_bytes(),
                             b"foreign record\n")
            self.assertEqual(
                module._stat_id(os.stat(record)), foreign_id)
            self.assertEqual(genuine_keep.read_bytes(), genuine)

            # Later occupant: arrives after the
            # capture frees the slot, while the
            # replacement link is attempted.
            os.replace(genuine_keep, record)
            later = out / ".later-record"
            later.write_text("later record\n")
            later_id = module._stat_id(os.stat(later))
            real_link = module._link_fd_into
            installed = []

            def occupying_link(fd, page_name, link_dir_fd,
                               expected_id):
                if page_name == record.name \
                        and not installed:
                    installed.append(True)
                    os.replace(later, record)
                return real_link(fd, page_name, link_dir_fd,
                                 expected_id)

            with mock.patch.object(module, "_link_fd_into",
                                   occupying_link):
                module._published_record_write(
                    dir_fd, tag, "c" * 64, input_ids=set())
            self.assertTrue(installed)
            self.assertEqual(record.read_bytes(),
                             b"later record\n")
            self.assertEqual(
                module._stat_id(os.stat(record)), later_id)
            preserved = [p for p in out.glob(".bak-*")
                         if p.read_bytes() == genuine]
            self.assertTrue(preserved, os.listdir(out))
        finally:
            os.close(dir_fd)

    def test_verified_predecessor_survives_displacement_at_retirement(self):
        # Retirement runs after the final checks;
        # a displacement found right after it
        # recovers the predecessor from the open
        # recovery descriptor under a name the
        # error truthfully reports.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name

        def displacing_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            peer = self.root / "peer.md"
            peer.write_bytes(b"peer file\n")
            os.replace(peer, self.page)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  displacing_retire), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("displaced after commit", buf.getvalue())
        self.assertEqual(self.page.read_bytes(), b"peer file\n")
        out = self.root / "audit-page"
        kept = [n for n in os.listdir(out)
                if (out / n).is_file()
                and (out / n).read_bytes() == published]
        self.assertTrue(kept, os.listdir(out))
        self.assertIn(kept[0], buf.getvalue())

    def test_retry_sweep_keeps_a_capture_whose_second_link_vanished(self):
        # The sweep drops a redundant .trash-
        # capture only while redundancy survives
        # the deletion itself: the second link is
        # removed after the sweep's stat observes
        # two links, during the registry update,
        # and the capture must survive under its
        # original name with the run completing.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        self.page.write_text("previous page\n")
        tag = module._scratch_tag("eia-audit.md")
        trash = out / f".trash-{tag}-abc123def456.tmp"
        trash.write_text("captured draft\n")
        second = out / ".bak-second.tmp"
        os.link(trash, second)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_add(
                dir_fd, tag, trash.name,
                module._stat_id(os.stat(trash)))
        finally:
            os.close(dir_fd)
        real_add = module._registry_add
        state = {"dropped": False}

        def dropping_add(dir_fd, tag_, name, entry_id,
                         input_ids=None):
            result = real_add(dir_fd, tag_, name, entry_id,
                              input_ids)
            if name.startswith(".trash-") \
                    and name != trash.name \
                    and not state["dropped"]:
                state["dropped"] = True
                os.unlink(second)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_registry_add",
                                  dropping_add), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["dropped"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("page_sha256", buf.getvalue())
        self.assertTrue(trash.exists(), os.listdir(out))
        self.assertEqual(trash.read_text(), "captured draft\n")

    def test_byte_identical_replacement_is_retained_not_retired(self):
        # Retirement is authorized by the recorded
        # instance, not by name and bytes alone: a
        # byte-identical copy another workflow
        # installed at the canonical name is a
        # different instance, so its backup is
        # retained for recovery instead of retired.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        copy = self.root / "copy.md"
        copy.write_bytes(published)
        os.replace(copy, self.page)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        out = json.loads(second.stdout)
        self.assertIn("previous_page_backup", out)
        self.assertEqual(
            Path(out["previous_page_backup"]).read_bytes(),
            published)

    def test_rollback_capture_losing_its_source_does_not_reinstate(self):
        # A capture whose source vanishes after the
        # trash link is made is the same empty
        # slot as a capture that finds nothing:
        # rollback must not reinstate the
        # predecessor over a slot a peer may have
        # deliberately emptied.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        self.page.write_text("failed page\n")
        owned_id = module._stat_id(os.stat(self.page))
        backup = out / ".bak-test.tmp"
        backup.write_text("previous page\n")
        real_replace = os.replace
        state = {"withdrew": False}

        def withdrawing_replace(src, dst, *,
                                src_dir_fd=None,
                                dst_dir_fd=None):
            if src == "eia-audit.md" \
                    and isinstance(dst, str) \
                    and dst.startswith(".trash-") \
                    and not state["withdrew"]:
                state["withdrew"] = True
                self.page.unlink()
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            backup_fd = os.open(backup, os.O_RDONLY)
            backup_id = module._stat_id(os.fstat(backup_fd))
            with mock.patch.object(os, "replace",
                                   withdrawing_replace):
                note = module._rollback_publication(
                    dir_fd, "eia-audit.md", owned_id,
                    backup.name, backup_id, backup_fd,
                    restore_previous=True)
        finally:
            os.close(dir_fd)
        self.assertTrue(state["withdrew"])
        self.assertIn("not reinstated", note)
        self.assertFalse(self.page.exists())
        self.assertEqual(backup.read_text(), "previous page\n")

    def test_page_edited_in_place_at_retirement_fails_the_receipt(self):
        # Retirement runs after the final folder
        # and retained checks, and the published
        # bytes are re-read after it: an in-place
        # edit during retirement keeps the inode,
        # so identity alone would vouch for stale
        # bytes. The receipt is withheld and the
        # predecessor is recovered.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name

        def editing_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            fd = os.open(self.page, os.O_WRONLY)
            try:
                os.write(fd, b"peer in-place edit\n")
                os.ftruncate(fd, len(b"peer in-place edit\n"))
            finally:
                os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  editing_retire), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual(self.page.read_bytes(),
                         b"peer in-place edit\n")
        out = self.root / "audit-page"
        kept = [n for n in os.listdir(out)
                if (out / n).is_file()
                and (out / n).read_bytes() == published]
        self.assertTrue(kept, os.listdir(out))
        self.assertIn(kept[0], buf.getvalue())

    def test_retained_backup_swapped_during_final_resolution_is_recovered(self):
        # The retained backup is revalidated after
        # the final folder resolution, not only
        # after the first: a swap during that last
        # lookup recovers the predecessor from the
        # recovery descriptor, and the receipt
        # names the recovered file.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_resolve = module._effective_dir_path
        out = self.root / "audit-page"
        state = {"calls": 0, "swapped": False}

        def swapping_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            state["calls"] += 1
            if state["calls"] == 2 and not state["swapped"]:
                state["swapped"] = True
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        break
            return resolved

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  swapping_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), foreign)
        peer_kept = [p for p in out.glob(".bak-*")
                     if p.read_bytes() == b"peer file\n"]
        self.assertEqual(len(peer_kept), 1)
        self.assertNotEqual(kept, peer_kept[0])

    def test_folder_moved_during_final_hash_is_named_in_receipt(self):
        # The folder can move while the final
        # published-bytes hash runs after
        # retirement: the receipt is built from a
        # folder resolution paired with that hash,
        # so it names the folder's current path.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name
        real_hash = module._hash_fd
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        state = {"retired": False, "moved": False}

        def marking_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            state["retired"] = True
            return result

        def moving_hash(fd):
            if state["retired"] and not state["moved"]:
                state["moved"] = True
                os.rename(out, moved)
            return real_hash(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  marking_retire), \
                mock.patch.object(module, "_hash_fd",
                                  moving_hash), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["moved"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        page_path = Path(receipt["page"])
        self.assertEqual(page_path.parent, moved)
        self.assertEqual(page_path.read_bytes(), published)

    def test_error_report_drops_capture_record_before_naming_it(self):
        # On an error path the previous page may
        # survive only as a registered .trash-
        # capture: the report names it only after
        # its sweep record is dropped, so the next
        # run cannot delete the reported path.
        import contextlib
        import io
        import re
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        out = self.root / "audit-page"
        tag = hashlib.sha256(b"eia-audit.md").hexdigest()
        real_resolve = module._effective_dir_path
        state = {"calls": 0}

        def failing_resolve(dir_fd, fallback):
            state["calls"] += 1
            if state["calls"] == 2:
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == published:
                        candidate.unlink()
                raise OSError("folder cannot be named")
            return real_resolve(dir_fd, fallback)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  failing_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        match = re.search(r"kept as (\.trash-[0-9a-f-]+\.tmp)",
                          buf.getvalue())
        self.assertIsNotNone(match, buf.getvalue())
        capture_name = match.group(1)
        self.assertEqual((out / capture_name).read_bytes(),
                         published)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            entries = module._registry_read(dir_fd, tag)
        finally:
            os.close(dir_fd)
        self.assertNotIn(capture_name, entries)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertTrue((out / capture_name).exists())


    def test_malformed_instance_number_is_rejected_not_fatal(self):
        # A five-line record whose instance field
        # carries a non-ASCII digit passes
        # str.isdigit but int() rejects it: parsing
        # must treat the record as proving nothing
        # (return None), never raise into the
        # publication that read it.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            workspace = module._record_workspace_id(dir_fd)
            self.assertIsNotNone(workspace)
            name = module._published_record_name(tag)
            payload = (
                f"# audit-page published {tag}\n"
                f"{'a' * 64}\n"
                f"{workspace}\n"
                "1:\u00b2\n"
                f"{'b' * 64}\n")
            fd = os.open(name, os.O_CREAT | os.O_EXCL
                         | os.O_WRONLY, 0o600,
                         dir_fd=dir_fd)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            self.assertIsNone(
                module._published_record_parse(dir_fd, tag))
            # The writer's occupant check applies the
            # same parsing: a malformed occupant is
            # simply not ours and is left in place.
            module._published_record_write(
                dir_fd, tag, "c" * 64)
            with open(out / name, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), payload)
        finally:
            os.close(dir_fd)

    def test_page_edited_during_last_folder_lookup_fails_receipt(self):
        # The pairing pass hashes the page, then
        # resolves the folder again: an in-place
        # edit during that last lookup keeps the
        # inode, so identity checks still pass.
        # The pass must re-read the page after the
        # lookup and withhold the receipt instead
        # of vouching for the pre-edit digest.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_resolve = module._effective_dir_path
        state = {"calls": 0, "edited": False}

        def editing_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            state["calls"] += 1
            if state["calls"] == 4 and not state["edited"]:
                state["edited"] = True
                fd = os.open(self.page, os.O_WRONLY)
                try:
                    os.write(fd, b"peer in-place edit\n")
                    os.ftruncate(
                        fd, len(b"peer in-place edit\n"))
                finally:
                    os.close(fd)
            return resolved

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  editing_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["edited"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertIn("changed after commit", buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        self.assertEqual(self.page.read_bytes(),
                         b"peer in-place edit\n")
        out = self.root / "audit-page"
        kept = [n for n in os.listdir(out)
                if (out / n).is_file()
                and (out / n).read_bytes() == published]
        self.assertTrue(kept, os.listdir(out))
        self.assertTrue(
            any(name in buf.getvalue() for name in kept),
            buf.getvalue())

    def test_retained_backup_swapped_at_final_pairing_lookup_is_recovered(self):
        # Coverage for the final pairing pass: the
        # backup swap lands during the post-hash
        # folder lookup, after the pre-loop and
        # first pairing checks have already passed
        # with the backup intact. The retained
        # revalidation after that lookup must
        # recover the predecessor, and the receipt
        # must name the recovered file, not the
        # swapped one.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_resolve = module._effective_dir_path
        out = self.root / "audit-page"
        state = {"calls": 0, "swapped": False}

        def swapping_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            state["calls"] += 1
            if state["calls"] == 4 and not state["swapped"]:
                state["swapped"] = True
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        break
            return resolved

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  swapping_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"])
        self.assertGreaterEqual(state["calls"], 5)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), foreign)
        peer_kept = [p for p in out.glob(".bak-*")
                     if p.read_bytes() == b"peer file\n"]
        self.assertEqual(len(peer_kept), 1)
        self.assertNotEqual(kept, peer_kept[0])

    def test_retry_sweep_keeps_capture_when_second_link_vanishes_at_unlink(self):
        # The second link vanishes after the
        # sweep's final redundancy observation, at
        # the unlink itself, descriptor-copy
        # recovery is forced to fail, and the
        # descriptor restore link is forced to
        # fail too: the capture must still survive
        # under its verified protective name,
        # because a protective name bound before
        # the unlink keeps the inode named
        # throughout. The restore links from the
        # descriptor, never by the protective
        # pathname, so a failed restore keeps the
        # protective name instead of installing
        # whatever that name holds.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        self.page.write_text("previous page\n")
        tag = module._scratch_tag("eia-audit.md")
        trash = out / f".trash-{tag}-abc123def456.tmp"
        trash.write_text("captured draft\n")
        second = out / ".bak-second.tmp"
        os.link(trash, second)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_add(
                dir_fd, tag, trash.name,
                module._stat_id(os.stat(trash)))
        finally:
            os.close(dir_fd)
        real_unlink = os.unlink
        real_link_fd = module._link_fd_into
        state = {"dropped": False}

        def dropping_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            if isinstance(name, str) \
                    and name.startswith(".trash-") \
                    and name != trash.name \
                    and not state["dropped"]:
                state["dropped"] = True
                real_unlink(second)
            return real_unlink(path, *args, **kwargs)

        def failing_entry_link(fd, page_name, dir_fd_,
                               expected_id):
            if page_name == trash.name:
                return False
            return real_link_fd(fd, page_name, dir_fd_,
                                expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  dropping_unlink), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_entry_link), \
                mock.patch.object(module, "_retain_backup_name",
                                  lambda *a, **k: (None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["dropped"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("page_sha256", buf.getvalue())
        if trash.exists():
            self.assertEqual(trash.read_text(),
                             "captured draft\n")
        kept = [n for n in os.listdir(out)
                if n.startswith(".bak-")
                and n != second.name
                and (out / n).is_file()
                and (out / n).read_text() == "captured draft\n"]
        self.assertTrue(kept, os.listdir(out))

    def test_predecessor_named_through_final_checks_when_resolution_fails(self):
        # Retirement runs only after the pairing
        # checks pass: when folder resolution
        # fails during pairing and descriptor-copy
        # recovery is forced to fail, the verified
        # predecessor still holds its backup name,
        # so the error report names it and its
        # bytes survive.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_resolve = module._effective_dir_path
        state = {"calls": 0}

        def failing_resolve(dir_fd, fallback):
            state["calls"] += 1
            if state["calls"] == 4:
                raise OSError("folder cannot be named")
            return real_resolve(dir_fd, fallback)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  failing_resolve), \
                mock.patch.object(module, "_retain_backup_name",
                                  lambda *a, **k: (None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        out = self.root / "audit-page"
        kept = [n for n in os.listdir(out)
                if (out / n).is_file()
                and (out / n).read_bytes() == published]
        self.assertTrue(kept, os.listdir(out))
        self.assertTrue(
            any(name in buf.getvalue() for name in kept),
            buf.getvalue())


    def _sweep_capture_setup(self, module):
        out = self.root / "audit-page"
        out.mkdir()
        self.page.write_text("previous page\n")
        tag = module._scratch_tag("eia-audit.md")
        trash = out / f".trash-{tag}-abc123def456.tmp"
        trash.write_text("captured draft\n")
        second = out / ".bak-second.tmp"
        os.link(trash, second)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_add(
                dir_fd, tag, trash.name,
                module._stat_id(os.stat(trash)))
        finally:
            os.close(dir_fd)
        return out, trash, second

    def test_sweep_restore_mismatch_leaves_peer_entry(self):
        # A peer swaps the restored entry between
        # the restore link and the identity read:
        # the mismatch must leave the peer's entry
        # in place and keep the capture under its
        # protective name, never delete the peer.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out, trash, second = self._sweep_capture_setup(module)
        real_unlink = os.unlink
        real_link = os.link
        state = {"dropped": False, "swapped": False}

        def dropping_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            if isinstance(name, str) \
                    and name.startswith(".trash-") \
                    and name != trash.name \
                    and not state["dropped"]:
                state["dropped"] = True
                real_unlink(second)
            return real_unlink(path, *args, **kwargs)

        def swapping_link(src, dst, *args, **kwargs):
            result = real_link(src, dst, *args, **kwargs)
            if os.fspath(dst) == trash.name \
                    and not state["swapped"]:
                state["swapped"] = True
                real_unlink(trash)
                trash.write_text("peer draft\n")
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  dropping_unlink), \
                mock.patch.object(module.os, "link",
                                  swapping_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(trash.read_text(), "peer draft\n")
        kept = [n for n in os.listdir(out)
                if n.startswith(".bak-")
                and (out / n).read_text() == "captured draft\n"]
        self.assertTrue(kept, os.listdir(out))

    def test_sweep_keeps_protective_name_on_stale_link_count(self):
        # The second link vanishes while the sweep
        # removes the protective name on a stale
        # link count, and copy recovery fails: the
        # protective name must survive instead, so
        # the capture keeps a name.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out, trash, second = self._sweep_capture_setup(module)
        real_unlink = os.unlink
        real_link_fd = module._link_fd_into
        state = {"capture_unlinked": False, "dropped": False}

        def dropping_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            if isinstance(name, str) \
                    and name.startswith(".trash-") \
                    and name != trash.name:
                if not state["capture_unlinked"]:
                    state["capture_unlinked"] = True
                elif not state["dropped"]:
                    state["dropped"] = True
                    real_unlink(second)
            return real_unlink(path, *args, **kwargs)

        def failing_entry_link(fd, page_name, dir_fd_,
                               expected_id):
            if page_name == trash.name:
                return False
            return real_link_fd(fd, page_name, dir_fd_,
                                expected_id)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  dropping_unlink), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_entry_link), \
                mock.patch.object(module, "_retain_backup_name",
                                  lambda *a, **k: (None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        kept = [n for n in os.listdir(out)
                if n.startswith(".bak-") and n != second.name
                and (out / n).is_file()
                and (out / n).read_text() == "captured draft\n"]
        self.assertTrue(kept, os.listdir(out))

    def test_folder_moved_during_final_hash_names_new_path(self):
        # The folder moves during the final page
        # hash, after its path was resolved: the
        # receipt must name the page under the
        # folder's new path, not the stale one.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_resolve = module._effective_dir_path
        real_hash = module._hash_fd
        state = {"calls": 0, "armed": False, "moved": False}
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"

        def arming_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            state["calls"] += 1
            if state["calls"] == 4:
                state["armed"] = True
            return resolved

        def moving_hash(fd):
            digest = real_hash(fd)
            if state["armed"] and not state["moved"]:
                state["moved"] = True
                os.rename(out, moved)
            return digest

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  arming_resolve), \
                mock.patch.object(module, "_hash_fd",
                                  moving_hash), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["moved"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        page_path = Path(receipt["page"])
        self.assertEqual(page_path.parent, moved)
        self.assertTrue(page_path.is_file())

    def test_page_edited_during_protective_cleanup_fails_receipt(self):
        # An in-place edit lands during the final
        # protective-name cleanup, after the last
        # page check: the receipt must be withheld.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        real_remove = module._remove_if_id
        state = {"edited": False}

        def editing_remove(dir_fd, name, expected_id, tag,
                           input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if name.startswith(".bak-") and result \
                    and not state["edited"]:
                state["edited"] = True
                fd = os.open(self.page, os.O_WRONLY)
                try:
                    os.write(fd, b"peer in-place edit\n")
                    os.ftruncate(
                        fd, len(b"peer in-place edit\n"))
                finally:
                    os.close(fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_remove_if_id",
                                  editing_remove), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["edited"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())

    def test_incomplete_retirement_names_surviving_predecessor(self):
        # The protective-name unlink fails after
        # retirement: the receipt must name the
        # surviving predecessor instead of
        # reporting a completed retirement.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name
        real_unlink = os.unlink
        real_replace = os.replace
        state = {"armed": False, "failed": False,
                 "protective_attempted": False}
        captured_from = {}

        def arming_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            if result:
                state["armed"] = True
            return result

        def tracking_replace(src, dst, *args, **kwargs):
            captured_from[os.fspath(dst)] = os.fspath(src)
            return real_replace(src, dst, *args, **kwargs)

        def failing_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            source = captured_from.get(name, "")
            if state["armed"] \
                    and isinstance(source, str) \
                    and source.startswith(".bak-"):
                state["protective_attempted"] = True
                state["failed"] = True
                raise OSError("unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  arming_retire), \
                mock.patch.object(module.os, "replace",
                                  tracking_replace), \
                mock.patch.object(module.os, "unlink",
                                  failing_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["protective_attempted"])
        self.assertTrue(state["failed"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), published)

    def test_failed_protective_link_keeps_backup_name(self):
        # Every protective-link attempt fails and
        # folder resolution then fails with copy
        # recovery forced to fail: the verified
        # backup name must survive and be named,
        # not retired into descriptor-only reach.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_link_fd = module._link_fd_into
        real_resolve = module._effective_dir_path
        state = {"resolve_calls": 0, "armed": False}

        def failing_protective(fd, page_name, dir_fd_,
                               expected_id):
            # The protective binding runs after the
            # pairing resolutions: fail its .bak-
            # links, and only those.
            if page_name.startswith(".bak-") \
                    and state["resolve_calls"] >= 3:
                state["armed"] = True
                return False
            return real_link_fd(fd, page_name, dir_fd_,
                                expected_id)

        def failing_resolve(dir_fd, fallback):
            if state["armed"]:
                raise OSError("folder cannot be named")
            state["resolve_calls"] += 1
            return real_resolve(dir_fd, fallback)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_protective), \
                mock.patch.object(module, "_effective_dir_path",
                                  failing_resolve), \
                mock.patch.object(module, "_retain_backup_name",
                                  lambda *a, **k: (None, None)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["armed"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertNotIn("share_pct", buf.getvalue())
        out = self.root / "audit-page"
        kept = [n for n in os.listdir(out)
                if (out / n).is_file()
                and (out / n).read_bytes() == published]
        self.assertTrue(kept, os.listdir(out))
        self.assertTrue(
            any(name in buf.getvalue() for name in kept),
            buf.getvalue())

    def test_sweep_restore_links_capture_by_descriptor(self):
        # A peer swaps the protective name between
        # the link-count read and the restore: the
        # restore must link the captured inode from
        # its descriptor, never the peer entry now
        # sitting under the protective name, and the
        # capture keeps a verified backup name.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        out, trash, second = self._sweep_capture_setup(module)
        real_unlink = os.unlink
        real_link = os.link
        state = {"dropped": False, "swapped": False,
                 "protective": None}

        def dropping_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            if isinstance(name, str) \
                    and name.startswith(".trash-") \
                    and name != trash.name \
                    and not state["dropped"]:
                state["dropped"] = True
                real_unlink(second)
            return real_unlink(path, *args, **kwargs)

        def swapping_link(src, dst, *args, **kwargs):
            if os.fspath(dst) == trash.name \
                    and not state["swapped"]:
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.name != second.name \
                            and candidate.read_text() \
                            == "captured draft\n":
                        state["swapped"] = True
                        state["protective"] = candidate.name
                        real_unlink(candidate)
                        candidate.write_text("peer draft\n")
                        break
            return real_link(src, dst, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  dropping_unlink), \
                mock.patch.object(module.os, "link",
                                  swapping_link), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"])
        self.assertEqual(code, 0, buf.getvalue())
        # The entry holds the capture again, or
        # stays absent while the capture survives
        # under its backup name (the descriptor
        # link cannot resurrect a nameless inode);
        # it never holds the peer's entry.
        if trash.exists():
            self.assertEqual(trash.read_text(),
                             "captured draft\n")
        self.assertEqual(
            (out / state["protective"]).read_text(),
            "peer draft\n")
        kept = [n for n in os.listdir(out)
                if n.startswith(".bak-")
                and n != state["protective"]
                and (out / n).read_text() == "captured draft\n"]
        self.assertTrue(kept, os.listdir(out))

    def test_extra_capture_removal_failure_keeps_predecessor_named(self):
        # Only the extra capture's cleanup unlink
        # fails; the protective removal would
        # succeed. Retirement is still incomplete:
        # the predecessor survives, so the receipt
        # must name it instead of reporting a
        # completed retirement.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name
        real_unlink = os.unlink
        real_replace = os.replace
        state = {"armed": False, "extra_attempted": False,
                 "extra_failed": False}
        captured_from = {}

        def arming_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            if result:
                state["armed"] = True
            return result

        def tracking_replace(src, dst, *args, **kwargs):
            captured_from[os.fspath(dst)] = os.fspath(src)
            return real_replace(src, dst, *args, **kwargs)

        def failing_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            source = captured_from.get(name, "")
            if state["armed"] \
                    and isinstance(source, str) \
                    and source \
                    and not source.startswith(".bak-") \
                    and not state["extra_failed"]:
                state["extra_attempted"] = True
                state["extra_failed"] = True
                raise OSError("unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  arming_retire), \
                mock.patch.object(module.os, "replace",
                                  tracking_replace), \
                mock.patch.object(module.os, "unlink",
                                  failing_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["extra_attempted"])
        self.assertTrue(state["extra_failed"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), published)

    def test_retained_name_swapped_during_cleanup_reread_is_recovered(self):
        # The protective unlink fails, so the
        # receipt will name the protective entry;
        # a peer then swaps that name during the
        # cleanup reread. The receipt must name
        # the recovered predecessor, never the
        # peer replacement.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        published = self.page.read_bytes()
        real_retire = module._retire_backup_name
        real_unlink = os.unlink
        real_replace = os.replace
        real_hash = module._hash_fd
        out = self.root / "audit-page"
        state = {"armed": False, "failed": False,
                 "swapped": False, "peer_name": None}
        captured_from = {}

        def arming_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            if result:
                state["armed"] = True
            return result

        def tracking_replace(src, dst, *args, **kwargs):
            captured_from[os.fspath(dst)] = os.fspath(src)
            return real_replace(src, dst, *args, **kwargs)

        def failing_unlink(path, *args, **kwargs):
            name = os.fspath(path)
            source = captured_from.get(name, "")
            if state["armed"] \
                    and isinstance(source, str) \
                    and source.startswith(".bak-") \
                    and not state["failed"]:
                state["failed"] = True
                raise OSError("unlink failed")
            return real_unlink(path, *args, **kwargs)

        def swapping_hash(fd):
            digest = real_hash(fd)
            if state["failed"] and not state["swapped"]:
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == published:
                        state["swapped"] = True
                        state["peer_name"] = candidate.name
                        peer = self.root / "peer.md"
                        peer.write_bytes(b"peer replacement\n")
                        os.rename(peer, candidate)
                        break
            return digest

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  arming_retire), \
                mock.patch.object(module.os, "replace",
                                  tracking_replace), \
                mock.patch.object(module.os, "unlink",
                                  failing_unlink), \
                mock.patch.object(module, "_hash_fd",
                                  swapping_hash), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["failed"])
        self.assertTrue(state["swapped"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), published)
        self.assertNotEqual(kept.name, state["peer_name"])
        self.assertEqual(
            (out / state["peer_name"]).read_bytes(),
            b"peer replacement\n")

    def test_editor_correction_after_retire_digest_check_is_preserved(self):
        # An editor holds the old draft open and
        # writes a correction after retirement's
        # digest recheck but before the protective
        # name is removed: the correction must
        # survive under the named backup instead
        # of disappearing with the last link.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_retire = module._retire_backup_name
        state = {"corrected": False}

        def correcting_retire(*args, **kwargs):
            result = real_retire(*args, **kwargs)
            if result and not state["corrected"]:
                state["corrected"] = True
                os.lseek(editor, 0, os.SEEK_SET)
                os.write(editor, correction)
                os.ftruncate(editor, len(correction))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  correcting_retire), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_editor_correction_during_protective_removal_is_recovered(self):
        # The correction lands while the protective
        # name is being removed, after every
        # pre-removal check: the run must detect
        # the changed predecessor bytes through
        # its descriptor and name a recovered copy
        # instead of reporting a clean retirement.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_remove = module._remove_if_id
        state = {"corrected": False}

        def correcting_remove(dir_fd, name, expected_id, tag,
                              input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if name.startswith(".bak-") and result \
                    and not state["corrected"]:
                state["corrected"] = True
                os.lseek(editor, 0, os.SEEK_SET)
                os.write(editor, correction)
                os.ftruncate(editor, len(correction))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_remove_if_id",
                                  correcting_remove), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_receipt_syncs_page_and_directory(self):
        # A success receipt must not outrun the
        # disk: the staged page bytes and the
        # output directory's namespace updates are
        # synced before the receipt is issued, so
        # a host crash cannot leave a valid
        # receipt naming a page that never landed.
        # Record each descriptor's identity while
        # it is open: a bare directory sync must
        # not satisfy this test when the staged
        # page sync is missing.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_fsync = os.fsync
        synced_ids = []

        def recording_fsync(fd):
            result = real_fsync(fd)
            bound = os.fstat(fd)
            synced_ids.append((bound.st_dev, bound.st_ino))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  recording_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        page_st = os.stat(self.page)
        dir_st = os.stat(self.page.parent)
        self.assertIn((page_st.st_dev, page_st.st_ino),
                      synced_ids)
        self.assertIn((dir_st.st_dev, dir_st.st_ino),
                      synced_ids)

    def test_first_run_syncs_work_root_for_new_output_dir(self):
        # Creating audit-page in the work root is
        # a namespace update in the root: syncing
        # the new directory alone does not persist
        # its entry, so a crash could leave a
        # receipt naming a directory whose
        # creation never landed.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_fsync = os.fsync
        synced_ids = []

        def recording_fsync(fd):
            result = real_fsync(fd)
            bound = os.fstat(fd)
            synced_ids.append((bound.st_dev, bound.st_ino))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  recording_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        root_st = os.stat(self.root)
        self.assertIn((root_st.st_dev, root_st.st_ino),
                      synced_ids)

    def test_retry_syncs_work_root_after_failed_first_sync(self):
        # A first run that creates audit-page
        # but fails the work-root sync leaves
        # the folder behind: a retry must sync
        # the bound work root before success
        # instead of skipping the sync on
        # FileExistsError, or a crash could
        # lose the folder entry behind a valid
        # receipt.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        real_fsync = os.fsync
        root_st = os.stat(self.root)
        root_id = (root_st.st_dev, root_st.st_ino)

        def failing_root_fsync(fd):
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == root_id:
                raise OSError(
                    "simulated work-root sync failure")
            return real_fsync(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  failing_root_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            first_code = module.main(["run.py", "eia-audit"])
        self.assertEqual(first_code, 4, buf.getvalue())
        self.assertTrue((self.root / "audit-page").is_dir())
        synced_ids = []

        def recording_fsync(fd):
            result = real_fsync(fd)
            bound = os.fstat(fd)
            synced_ids.append((bound.st_dev, bound.st_ino))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  recording_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn(root_id, synced_ids)

    def test_edit_during_final_sync_withholds_receipt(self):
        # The directory sync must complete before
        # the final receipt checks accept the
        # page: an editor changing the page
        # during the sync must not leave a
        # receipt vouching for the staged digest.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        real_fsync = os.fsync
        dir_st = os.stat(self.page.parent)
        dir_id = (dir_st.st_dev, dir_st.st_ino)
        state = {"edited": False}

        def editing_fsync(fd):
            result = real_fsync(fd)
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == dir_id \
                    and not state["edited"]:
                state["edited"] = True
                editor = os.open(self.page, os.O_RDWR)
                try:
                    os.write(editor, b"editor during sync\n")
                    os.ftruncate(editor, 19)
                finally:
                    os.close(editor)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  editing_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["edited"])
        self.assertEqual(code, 4, buf.getvalue())

    def test_final_sync_failure_names_retained_predecessor(self):
        # A directory sync failure after the
        # predecessor was retained must name the
        # retained predecessor: exit 4 alone
        # leaves the operator unable to locate
        # the previous page the run kept.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_fsync = os.fsync
        dir_st = os.stat(self.page.parent)
        dir_id = (dir_st.st_dev, dir_st.st_ino)

        def failing_fsync(fd):
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == dir_id:
                raise OSError("simulated sync failure")
            return real_fsync(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  failing_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        self.assertIn("kept as .bak-", error)
        kept_name = error.rsplit("kept as ", 1)[1].strip()
        kept = self.page.parent / kept_name
        self.assertEqual(kept.read_bytes(), foreign)

    def test_edited_predecessor_survives_recovery_copy_failure(self):
        # A correction landing during protective
        # removal must stay reachable under a
        # name on the edited inode itself: when
        # the post-removal recovery copy fails
        # (ENOSPC), the edited predecessor must
        # not become inaccessible.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_remove = module._remove_if_id
        real_open = os.open
        real_write = os.write
        state = {"corrected": False}
        copy_fds = set()

        def correcting_remove(dir_fd, name, expected_id, tag,
                              input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if name.startswith(".bak-") and result \
                    and not state["corrected"]:
                state["corrected"] = True
                os.lseek(editor, 0, os.SEEK_SET)
                os.write(editor, correction)
                os.ftruncate(editor, len(correction))
            return result

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated copy failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_remove_if_id",
                                  correcting_remove), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_failed_render_cleanup_never_deletes_peer_replacement(self):
        # A failed render cleans up its staging
        # name by identity check then unlink: a
        # peer replacement swapped in between
        # must survive the cleanup, never be
        # deleted as if it were this run's
        # scratch.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        peer_bytes = b"peer replacement\n"
        real_fsync = os.fsync
        real_stat = os.stat
        state = {"armed": False, "swapped": False}

        def failing_fsync(fd):
            try:
                target = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                target = ""
            if ".tmp-" in target and not state["armed"]:
                state["armed"] = True
                raise OSError("simulated staging sync failure")
            return real_fsync(fd)

        def swap_in(path):
            state["swapped"] = True
            peer = self.page.parent / "peer-replacement.md"
            peer.write_bytes(peer_bytes)
            os.rename(peer, self.page.parent / path)

        def swapping_stat(path, *, dir_fd=None,
                          follow_symlinks=True):
            result = real_stat(path, dir_fd=dir_fd,
                               follow_symlinks=follow_symlinks)
            if state["armed"] and not state["swapped"] \
                    and isinstance(path, str) \
                    and path.startswith(".tmp-"):
                swap_in(path)
            return result

        real_replace = os.replace

        def swapping_replace(src, dst, *, src_dir_fd=None,
                             dst_dir_fd=None):
            # The verified removal helper captures
            # the staging entry with a rename
            # instead of statting it first: swap
            # the peer in just before that capture
            # so the helper must restore it.
            if state["armed"] and not state["swapped"] \
                    and isinstance(src, str) \
                    and src.startswith(".tmp-"):
                swap_in(src)
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "fsync",
                                  failing_fsync), \
                mock.patch.object(module.os, "stat",
                                  swapping_stat), \
                mock.patch.object(module.os, "replace",
                                  swapping_replace), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"], state)
        self.assertEqual(code, 4, buf.getvalue())
        survivors = [p for p in self.page.parent.iterdir()
                     if p.is_file()
                     and p.read_bytes() == peer_bytes]
        self.assertTrue(survivors,
                        "peer replacement was deleted")

    def test_guard_fallback_removal_never_deletes_swapped_entry(self):
        # The guard-link fallback removes the
        # wrong-inode guard entry by name after
        # an identity check: an entry swapped
        # in between must be restored, never
        # deleted.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        peer1 = b"first peer\n"
        peer2 = b"second peer\n"
        real_link_fd = module._link_fd_into
        real_link = os.link
        real_stat = os.stat
        state = {"guard": None, "linked": False,
                 "guard_stats": 0, "swapped": False,
                 "bak_links": 0}

        def failing_link_fd(fd, page_name, dir_fd, expected_id):
            # The guard link is the second backup
            # link main makes (the first retains
            # the predecessor during the commit):
            # fail only that one so the name-link
            # fallback runs.
            caller = sys._getframe(1).f_code.co_name
            if page_name.startswith(".bak-") \
                    and caller == "main":
                state["bak_links"] += 1
                if state["bak_links"] == 2:
                    state["guard"] = page_name
                    return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        def swapping_link(src, dst, *, src_dir_fd=None,
                          dst_dir_fd=None,
                          follow_symlinks=True):
            if dst == state["guard"] \
                    and isinstance(src, str) \
                    and src.startswith(".bak-") \
                    and not state["linked"]:
                state["linked"] = True
                peer = self.page.parent / "peer1.md"
                peer.write_bytes(peer1)
                os.rename(peer, self.page.parent / src)
            return real_link(src, dst, src_dir_fd=src_dir_fd,
                             dst_dir_fd=dst_dir_fd,
                             follow_symlinks=follow_symlinks)

        def swapping_stat(path, *, dir_fd=None,
                          follow_symlinks=True):
            result = real_stat(path, dir_fd=dir_fd,
                               follow_symlinks=follow_symlinks)
            if path == state["guard"]:
                state["guard_stats"] += 1
                if state["guard_stats"] == 1 \
                        and not state["swapped"]:
                    state["swapped"] = True
                    peer = self.page.parent / "peer2.md"
                    peer.write_bytes(peer2)
                    os.rename(peer, self.page.parent / path)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                mock.patch.object(module.os, "link",
                                  swapping_link), \
                mock.patch.object(module.os, "stat",
                                  swapping_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"], state)
        self.assertEqual(code, 0, buf.getvalue())
        survivors = [p for p in self.page.parent.iterdir()
                     if p.is_file()
                     and p.read_bytes() == peer2]
        self.assertTrue(survivors,
                        "swapped guard entry was deleted")

    def test_correction_during_guard_removal_survives_rewrite_failure(self):
        # A correction landing during the guard
        # removal must stay named until the
        # corrected copy is verified: when the
        # copy rewrite and the fallback retention
        # both fail (ENOSPC), the edited bytes
        # must still be reachable under a name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_remove = module._remove_if_id
        real_open = os.open
        real_write = os.write
        state = {"removals": 0, "corrected": False}
        copy_fds = set()

        def correcting_remove(dir_fd, name, expected_id, tag,
                              input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if name.startswith(".bak-") and result:
                state["removals"] += 1
                if state["removals"] == 2 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return result

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["corrected"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_remove_if_id",
                                  correcting_remove), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_correction_during_final_guard_removal_survives_rewrite_failure(self):
        # A correction landing during the final
        # guard removal must stay named until
        # the corrected copy is verified: the
        # final removal is the third successful
        # .bak- removal (protective, preceding
        # guard, final guard), and when the
        # copy rewrite and the fallback
        # retention both fail (ENOSPC), the
        # edited bytes must still be reachable
        # under a name instead of becoming
        # inaccessible with the last name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_remove = module._remove_if_id
        real_open = os.open
        real_write = os.write
        state = {"removals": 0, "corrected": False}
        copy_fds = set()

        def correcting_remove(dir_fd, name, expected_id, tag,
                              input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if name.startswith(".bak-") and result:
                state["removals"] += 1
                if state["removals"] == 3 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return result

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["corrected"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_remove_if_id",
                                  correcting_remove), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_copy_removal_failure_reports_backup(self):
        # When removing the redundant verified
        # copy fails, the copy stays as the
        # previous page's backup and the receipt
        # must name it: success without
        # previous_page_backup would hide the
        # retained predecessor.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_open = os.open
        real_replace = os.replace
        real_stat = os.stat
        copy_ids = set()
        state = {"blocked": False}

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                copy_ids.add((bound.st_dev, bound.st_ino))
            return fd

        def failing_replace(src, dst, *, src_dir_fd=None,
                            dst_dir_fd=None):
            if isinstance(src, str) \
                    and src.startswith(".bak-") \
                    and src_dir_fd is not None:
                try:
                    entry = real_stat(src, dir_fd=src_dir_fd,
                                      follow_symlinks=False)
                except OSError:
                    entry = None
                if entry is not None and (
                        entry.st_dev, entry.st_ino) in copy_ids:
                    state["blocked"] = True
                    raise OSError(
                        "simulated copy removal failure")
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "replace",
                                  failing_replace), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), predecessor)

    def test_guard_link_fallback_leaves_pre_stat_replacement(self):
        # The guard-link fallback stats the name it
        # just linked: an entry a writer swapped in
        # before that stat is the writer's, and the
        # fallback must leave it in place instead of
        # removing it under the observed identity.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        peer_bytes = b"writer replacement\n"
        real_link_fd = module._link_fd_into
        real_stat = os.stat
        state = {"guard": None, "swapped": False}

        def failing_link_fd(fd, page_name, dir_fd, expected_id):
            caller = sys._getframe(1).f_code.co_name
            if caller == "link_guard" \
                    and state["guard"] is None:
                state["guard"] = page_name
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        def swapping_stat(path, *, dir_fd=None,
                          follow_symlinks=True):
            if path == state["guard"] \
                    and not state["swapped"]:
                state["swapped"] = True
                peer = self.page.parent / "peer.md"
                peer.write_bytes(peer_bytes)
                os.rename(peer, self.page.parent / path)
            return real_stat(path, dir_fd=dir_fd,
                             follow_symlinks=follow_symlinks)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                mock.patch.object(module.os, "stat",
                                  swapping_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["swapped"], state)
        self.assertEqual(code, 0, buf.getvalue())
        survivors = [p for p in self.page.parent.iterdir()
                     if p.is_file()
                     and p.read_bytes() == peer_bytes]
        self.assertTrue(survivors,
                        "pre-stat replacement was deleted")

    def test_capture_stat_failure_preserves_predecessor(self):
        # A metadata check that fails on the final
        # guard capture must not read as a completed
        # retirement: the predecessor stays reachable
        # under a verified name the receipt reports.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_stat = os.stat
        state = {"failed": False}

        def failing_stat(path, *, dir_fd=None,
                         follow_symlinks=True):
            caller = sys._getframe(1).f_code.co_name
            if caller in ("drop_last_guard",
                          "capture_guard") \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["failed"] = True
                raise OSError(errno.EIO,
                              "simulated capture stat failure")
            return real_stat(path, dir_fd=dir_fd,
                             follow_symlinks=follow_symlinks)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["failed"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), predecessor)

    def test_correction_during_terminal_unlink_survives_copy_failure(self):
        # A correction landing at the terminal guard
        # unlink must stay reachable under a name:
        # when the recovery copy rewrite fails
        # (ENOSPC), the edited predecessor must not
        # become inaccessible with the last name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"corrected": False}
        copy_fds = set()

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["corrected"]:
                state["corrected"] = True
                os.lseek(editor, 0, os.SEEK_SET)
                real_write(editor, correction)
                os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["corrected"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_correction_during_second_terminal_unlink_survives(self):
        # The spare guard protects the first terminal
        # unlink; a correction landing at the second
        # unlink must stay named too: when the copy
        # rewrite fails (ENOSPC), the corrected bytes
        # must remain reachable under a name instead
        # of becoming inaccessible with the last name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"unlinks": 0, "corrected": False}
        copy_fds = set()

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
                if state["unlinks"] == 2 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["corrected"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_page_displaced_during_copy_removal_names_predecessor(self):
        # The verified copy stays named through the
        # final receipt checks: a page displaced while
        # the copy is being retired must refuse the
        # receipt with the predecessor still reachable
        # under the name the error reports, even when
        # copying from the descriptor fails (ENOSPC).
        import contextlib
        import errno
        import io
        import re
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_replace = os.replace
        real_open = os.open
        real_write = os.write
        real_stat = os.stat
        copy_ids = set()
        state = {"displaced": False}
        copy_fds = set()

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                copy_ids.add((bound.st_dev, bound.st_ino))
                copy_fds.add(fd)
            return fd

        def displacing_replace(src, dst, *, src_dir_fd=None,
                               dst_dir_fd=None):
            result = real_replace(src, dst,
                                  src_dir_fd=src_dir_fd,
                                  dst_dir_fd=dst_dir_fd)
            if not state["displaced"] \
                    and isinstance(src, str) \
                    and src.startswith(".bak-") \
                    and src_dir_fd is not None:
                try:
                    entry = real_stat(dst, dir_fd=dst_dir_fd,
                                      follow_symlinks=False)
                except OSError:
                    entry = None
                if entry is not None and (
                        entry.st_dev, entry.st_ino) in copy_ids:
                    state["displaced"] = True
                    peer = self.page.parent / "peer.md"
                    peer.write_bytes(b"peer page\n")
                    os.rename(peer, self.page)
            return result

        def failing_write(fd, data):
            if state["displaced"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated copy failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "replace",
                                  displacing_replace), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["displaced"], state)
        self.assertEqual(code, 4, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == predecessor]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_correction_during_third_terminal_unlink_survives(self):
        # The third terminal unlink must stay named
        # too: a correction landing there, with both
        # the copy rewrite and the descriptor
        # retention copy failing, must remain
        # reachable under the spare guard name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"unlinks": 0, "corrected": False}
        copy_fds = set()

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
                if state["unlinks"] == 3 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["corrected"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated recovery failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_correction_during_final_terminal_unlink_names_predecessor(self):
        # A correction landing at the final terminal
        # unlink, after the copy-current check, must
        # stay reachable: when the copy rewrite
        # fails, a verified predecessor name must
        # still hold the corrected bytes.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"unlinks": 0, "corrected": False,
                 "copy_id": None}

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
                if state["unlinks"] == 4 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def failing_write(fd, data):
            if state["corrected"] \
                    and state["copy_id"] is not None:
                bound = os.fstat(fd)
                if (bound.st_dev, bound.st_ino) \
                        == state["copy_id"]:
                    raise OSError(errno.ENOSPC,
                                  "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)

    def test_page_displaced_at_copy_unlink_names_predecessor(self):
        # The verified copy stays named through the
        # checks after its capture unlink: a page
        # displaced at that unlink must refuse the
        # receipt with the predecessor still
        # reachable under the name the error
        # reports, even when copying from the
        # descriptor fails (ENOSPC).
        import contextlib
        import errno
        import io
        import re
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        bound = os.stat(self.page)
        predecessor_id = (bound.st_dev, bound.st_ino)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_stat = os.stat
        state = {"displaced": False, "copy_id": None}
        copy_fds = set()

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                if state["copy_id"] is None:
                    state["copy_id"] = (bound.st_dev,
                                        bound.st_ino)
                copy_fds.add(fd)
            return fd

        def displacing_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if not state["displaced"] \
                    and caller == "main" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and dir_fd is not None \
                    and state["copy_id"] is not None:
                try:
                    entry = real_stat(path, dir_fd=dir_fd,
                                      follow_symlinks=False)
                except OSError:
                    entry = None
                if entry is not None and (
                        entry.st_dev, entry.st_ino) \
                        == state["copy_id"]:
                    state["displaced"] = True
                    peer = self.page.parent / "peer.md"
                    peer.write_bytes(b"peer page\n")
                    os.rename(peer, self.page)
                    # No backup-inode name may rescue
                    # the old code through recovery:
                    # withdraw every remaining name
                    # holding the predecessor inode,
                    # as the completed retirement
                    # already dropped them.
                    for name in os.listdir(
                            self.page.parent):
                        try:
                            held = real_stat(
                                name, dir_fd=dir_fd,
                                follow_symlinks=False)
                        except OSError:
                            continue
                        if (held.st_dev, held.st_ino) \
                                == predecessor_id:
                            real_unlink(name,
                                        dir_fd=dir_fd)
            return real_unlink(path, dir_fd=dir_fd)

        def failing_write(fd, data):
            # Every recovery write fails after the
            # displacement: the copy rewrite, the
            # descriptor retention copy, and the
            # registry rewrite that would un-scratch
            # a capture name.
            if state["displaced"]:
                raise OSError(errno.ENOSPC,
                              "simulated copy failure")
            return real_write(fd, data)

        real_replace = os.replace

        def losing_replace(src, dst, *, src_dir_fd=None,
                           dst_dir_fd=None):
            # Force the guard drop onto its lost path
            # so retirement completes through the
            # verified copy capture this test displaces
            # the page at.
            caller = sys._getframe(1).f_code.co_name
            if caller == "capture_guard":
                raise FileNotFoundError("simulated loss")
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  displacing_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "replace",
                                  losing_replace), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["displaced"], state)
        self.assertEqual(code, 4, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == predecessor]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_receipt_failure_releases_copy_descriptor(self):
        # main() releases every descriptor it owns
        # before returning: a receipt check that
        # refuses after the terminal drop must not
        # leak the verified copy's descriptor.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        real_unlink = os.unlink
        state = {"displaced": False}

        def displacing_unlink(path, *, dir_fd=None):
            result = real_unlink(path, dir_fd=dir_fd)
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["displaced"]:
                state["displaced"] = True
                peer = self.page.parent / "peer.md"
                peer.write_bytes(b"peer page\n")
                os.rename(peer, self.page)
            return result

        def open_fds():
            return len(os.listdir("/proc/self/fd"))

        before = open_fds()
        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  displacing_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["displaced"], state)
        self.assertEqual(code, 4, buf.getvalue())
        self.assertEqual(open_fds(), before,
                         "main() leaked a descriptor")

    def test_unverified_capture_stays_named_through_terminal_failure(self):
        # When the terminal capture cannot be examined
        # and cannot be restored, the capture still
        # holds the predecessor: the run must keep it
        # reachable under a name the receipt reports
        # instead of losing it when the copy rewrite
        # and the descriptor retention both fail.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_stat = os.stat
        real_replace = os.replace
        real_open = os.open
        real_write = os.write
        real_link_fd = module._link_fd_into
        state = {"unverified": False}
        copy_fds = set()

        def failing_stat(path, *, dir_fd=None,
                         follow_symlinks=True):
            caller = sys._getframe(1).f_code.co_name
            if caller == "capture_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["unverified"]:
                state["unverified"] = True
                raise OSError(errno.EIO,
                              "simulated capture stat failure")
            return real_stat(path, dir_fd=dir_fd,
                             follow_symlinks=follow_symlinks)

        def failing_replace(src, dst, *, src_dir_fd=None,
                            dst_dir_fd=None):
            if state["unverified"] \
                    and isinstance(src, str) \
                    and src.startswith(".trash-"):
                raise OSError(errno.EIO,
                              "simulated capture restore failure")
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        def failing_link_fd(fd, page_name, dir_fd, expected_id):
            if state["unverified"]:
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        real_rename_noreplace = module._rename_noreplace

        def failing_rename_noreplace(dir_fd, src, dst):
            if state["unverified"]:
                return False
            return real_rename_noreplace(dir_fd, src, dst)

        real_link = os.link

        def failing_link(src, dst, *, src_dir_fd=None,
                         dst_dir_fd=None, follow_symlinks=True):
            if state["unverified"] \
                    and isinstance(src, str) \
                    and src.startswith(".trash-"):
                raise OSError(errno.EIO,
                              "simulated capture link failure")
            return real_link(src, dst, src_dir_fd=src_dir_fd,
                             dst_dir_fd=dst_dir_fd,
                             follow_symlinks=follow_symlinks)

        real_registry_drop = module._registry_drop

        def failing_registry_drop(dir_fd, tag, name,
                                  input_ids=None):
            if state["unverified"]:
                return False
            return real_registry_drop(dir_fd, tag, name,
                                      input_ids)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["unverified"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated rewrite failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                mock.patch.object(module.os, "replace",
                                  failing_replace), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                mock.patch.object(module, "_rename_noreplace",
                                  failing_rename_noreplace), \
                mock.patch.object(module.os, "link",
                                  failing_link), \
                mock.patch.object(module, "_registry_drop",
                                  failing_registry_drop), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["unverified"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), predecessor)

    def test_rollback_keeps_durable_backup_when_holder_withdraws(self):
        # Rollback deduplication must not delete the
        # durable backup while the other holder can
        # disappear: withdrawing the restored page and
        # the backup name during the durable removal
        # must leave the predecessor reachable under
        # the name the error reports, even when the
        # recovery copy write fails (ENOSPC).
        import contextlib
        import errno
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        real_remove = module._remove_if_id
        real_retain_captured = module._retain_captured
        real_link_fd = module._link_fd_into
        real_open = os.open
        real_write = os.write
        real_unlink = os.unlink
        state = {"tampered": False, "withdrawn": False,
                 "durable": None}
        copy_fds = set()

        def recording_retain_captured(dir_fd, captured_name,
                                      tag, input_ids=None,
                                      expected_id=None):
            retained = real_retain_captured(
                dir_fd, captured_name, tag, input_ids,
                expected_id)
            if retained is not None:
                state["durable"] = retained
            return retained

        def failing_link_fd(fd, page_name, dir_fd, expected_id):
            if state["withdrawn"]:
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        def tampering_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not state["tampered"]:
                state["tampered"] = True
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        def withdrawing_remove(dir_fd, name, expected_id, tag,
                               input_ids=None):
            result = real_remove(dir_fd, name, expected_id,
                                 tag, input_ids)
            if state["tampered"] and result \
                    and name == state["durable"] \
                    and not state["withdrawn"]:
                state["withdrawn"] = True
                peer = self.page.parent / "peer.md"
                peer.write_bytes(b"peer page\n")
                os.rename(peer, self.page)
                for entry in self.page.parent.iterdir():
                    if entry.name.startswith(".bak-"):
                        real_unlink(entry.name, dir_fd=dir_fd)
            return result

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["withdrawn"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated recovery failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                mock.patch.object(module, "_remove_if_id",
                                  withdrawing_remove), \
                mock.patch.object(module, "_retain_captured",
                                  recording_retain_captured), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["tampered"], state)
        self.assertIsNotNone(state["durable"], state)
        self.assertEqual(code, 4, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == b"previous page\n"]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_fallback_install_keeps_capture_when_backup_withdraws(self):
        # Without atomic exchange, a failed install
        # captures the predecessor and cannot restore
        # it over a successor: the capture must stay
        # named until recovery is secured, so
        # withdrawing the backup name during the
        # capture cleanup cannot delete the
        # predecessor's last name.
        import contextlib
        import errno
        import io
        import re
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_link_fd = module._link_fd_into
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"slot_taken": False, "withdrawn": False}
        copy_fds = set()

        def failing_link_fd(fd, page_name, dir_fd, expected_id):
            if page_name == "eia-audit.md" \
                    and not state["slot_taken"]:
                state["slot_taken"] = True
                peer = self.page.parent / "peer.md"
                peer.write_bytes(b"peer page\n")
                os.rename(peer, self.page)
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        def withdrawing_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "main" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["withdrawn"]:
                state["withdrawn"] = True
                for entry in self.page.parent.iterdir():
                    if entry.name.startswith(".bak-"):
                        real_unlink(entry.name, dir_fd=dir_fd)
            return real_unlink(path, dir_fd=dir_fd)

        real_retain_captured = module._retain_captured

        def withdrawing_retain_captured(dir_fd, captured_name,
                                        tag, input_ids=None,
                                        expected_id=None):
            if state["slot_taken"] \
                    and isinstance(captured_name, str) \
                    and captured_name.startswith(".trash-") \
                    and not state["withdrawn"]:
                state["withdrawn"] = True
                for entry in self.page.parent.iterdir():
                    if entry.name.startswith(".bak-"):
                        real_unlink(entry.name, dir_fd=dir_fd)
            return real_retain_captured(
                dir_fd, captured_name, tag, input_ids,
                expected_id)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["withdrawn"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated recovery failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  lambda *args: False), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                mock.patch.object(module.os, "unlink",
                                  withdrawing_unlink), \
                mock.patch.object(module, "_retain_captured",
                                  withdrawing_retain_captured), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["slot_taken"], state)
        self.assertTrue(state["withdrawn"], state)
        self.assertEqual(code, 4, buf.getvalue())
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == b"previous page\n"]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_receipt_check_failure_names_predecessor_without_copy(self):
        # Retirement must keep a verified predecessor
        # name through the post-retirement receipt
        # checks: when a check then refuses the
        # receipt and copying from the descriptor
        # fails (ENOSPC), the error still names a
        # reachable predecessor.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        state = {"displaced": False}
        copy_fds = set()

        def displacing_unlink(path, *, dir_fd=None):
            result = real_unlink(path, dir_fd=dir_fd)
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["displaced"]:
                state["displaced"] = True
                peer = self.page.parent / "peer.md"
                peer.write_bytes(b"peer page\n")
                os.rename(peer, self.page)
            return result

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                copy_fds.add(fd)
            return fd

        def failing_write(fd, data):
            if state["displaced"] and fd in copy_fds:
                raise OSError(errno.ENOSPC,
                              "simulated copy failure")
            return real_write(fd, data)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  displacing_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["displaced"], state)
        self.assertEqual(code, 4, buf.getvalue())
        import re
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == predecessor]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_rollback_extra_capture_survives_holder_withdrawal(self):
        # Immediate rollback returns with an extra
        # predecessor capture: withdrawing the other
        # holder name while the capture is dropped
        # must not delete the predecessor's last
        # recovery link.
        import contextlib
        import io
        from unittest import mock
        (self.root / "audit-page").mkdir()
        self.page.write_text("previous page\n")
        module = self._load_module()
        real_exchange = module._rename_exchange
        real_unlink = os.unlink
        state = {"tampered": False, "withdrawn": False}

        def tampering_exchange(dir_fd, name_a, name_b):
            result = real_exchange(dir_fd, name_a, name_b)
            if result and not state["tampered"]:
                state["tampered"] = True
                fd = os.open("eia-audit.md",
                             os.O_WRONLY | os.O_TRUNC,
                             dir_fd=dir_fd)
                os.write(fd, b"tampered\n")
                os.close(fd)
            return result

        def withdrawing_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller in ("main", "_retain_captured") \
                    and isinstance(path, str) \
                    and path.startswith(".trash-") \
                    and not state["withdrawn"] \
                    and self.page.exists() \
                    and self.page.read_bytes() \
                    == b"previous page\n":
                state["withdrawn"] = True
                real_unlink("eia-audit.md", dir_fd=dir_fd)
            return real_unlink(path, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_rename_exchange",
                                  tampering_exchange), \
                mock.patch.object(module.os, "unlink",
                                  withdrawing_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["tampered"], state)
        self.assertTrue(state["withdrawn"], state)
        self.assertEqual(code, 4, buf.getvalue())
        import re
        error = json.loads(buf.getvalue())["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == b"previous page\n"]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_pairing_exhaustion_move_during_fallback_lookup_withholds(self):
        # The retained backup is swapped on every
        # pairing resolution, so pairing exhausts
        # into the fallback; the folder then moves
        # during the fallback's last lookup. The
        # receipt must not name the stale path:
        # it names the current path or is withheld.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        foreign = b"foreign predecessor\n"
        self.page.write_bytes(foreign)
        real_resolve = module._effective_dir_path
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        moved_again = self.root / "audit-page-moved-again"
        state = {"calls": 0, "swaps": 0, "moved": False}

        def swapping_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            state["calls"] += 1
            if state["calls"] in (2, 3, 4):
                peer = self.root / "peer.md"
                peer.write_bytes(b"peer file\n")
                for candidate in sorted(out.glob(".bak-*")):
                    if candidate.read_bytes() == foreign:
                        os.rename(peer, candidate)
                        state["swaps"] += 1
                        break
            if state["calls"] == 6 and not state["moved"]:
                os.rename(out, moved)
            if state["calls"] == 11 and not state["moved"]:
                state["moved"] = True
                os.rename(moved, moved_again)
            return resolved

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_effective_dir_path",
                                  swapping_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(state["swaps"], 3, state)
        self.assertTrue(state["moved"], state)
        if code == 0:
            receipt = json.loads(buf.getvalue())
            self.assertEqual(Path(receipt["page"]).parent,
                             moved_again)
        else:
            self.assertEqual(code, 4, buf.getvalue())
            self.assertNotIn("share_pct", buf.getvalue())

    def test_retirement_failure_move_during_final_lookup_withholds(self):
        # Retirement fails, so the protective
        # cleanup exit is skipped; the folder then
        # moves during retirement's final lookup.
        # The receipt must not name the stale
        # path: it names the current path or is
        # withheld.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        real_resolve = module._effective_dir_path
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"
        state = {"retire_seen": False, "calls": 0,
                 "moved": False}

        def failing_retire(*args, **kwargs):
            state["retire_seen"] = True
            return False

        def moving_resolve(dir_fd, fallback):
            resolved = real_resolve(dir_fd, fallback)
            if state["retire_seen"]:
                state["calls"] += 1
                if state["calls"] == 2 and not state["moved"]:
                    state["moved"] = True
                    os.rename(out, moved)
            return resolved

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module, "_retire_backup_name",
                                  failing_retire), \
                mock.patch.object(module, "_effective_dir_path",
                                  moving_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["moved"], state)
        if code == 0:
            receipt = json.loads(buf.getvalue())
            self.assertEqual(Path(receipt["page"]).parent,
                             moved)
        else:
            self.assertEqual(code, 4, buf.getvalue())
            self.assertNotIn("share_pct", buf.getvalue())


    def test_capture_owned_restores_foreign_entry_edited_in_place(self):
        # A competing page captured as foreign and
        # then edited in place through its writer's
        # open descriptor (same inode, new size and
        # mtime) must go back to the canonical path
        # with its edited bytes: the capture binding
        # is live, so recovery does not reject the
        # entry as a replacement and strand the
        # canonical path absent.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_bytes(b"owned page\n")
        expected = module._entry_id(page.stat())
        foreign = out / "foreign.md"
        foreign.write_bytes(b"foreign page\n")
        writer = os.open(foreign, os.O_RDWR)
        self.addCleanup(os.close, writer)
        real_stat = os.stat
        real_replace = os.replace
        state = {"edited": False, "swapped": False}

        def swapping_replace(src, dst, *, src_dir_fd=None,
                             dst_dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if not state["swapped"] \
                    and caller == "_capture_owned":
                state["swapped"] = True
                real_replace("foreign.md", "eia-audit.md",
                             src_dir_fd=src_dir_fd,
                             dst_dir_fd=dst_dir_fd)
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        def editing_stat(path, *, dir_fd=None,
                         follow_symlinks=True):
            result = real_stat(path, dir_fd=dir_fd,
                               follow_symlinks=follow_symlinks)
            caller = sys._getframe(1).f_code.co_name
            if not state["edited"] \
                    and caller == "_capture_owned" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["edited"] = True
                os.lseek(writer, 0, os.SEEK_END)
                os.write(writer, b"edited\n")
            return result

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(module.os, "stat",
                                   editing_stat), \
                    mock.patch.object(module.os, "replace",
                                      swapping_replace):
                status, name = module._capture_owned(
                    dir_fd, "eia-audit.md", expected, "t")
        finally:
            os.close(dir_fd)
        self.assertTrue(state["swapped"], state)
        self.assertTrue(state["edited"], state)
        self.assertEqual(status, "foreign")
        self.assertEqual(page.read_bytes(),
                         b"foreign page\nedited\n")

    def test_capture_owned_captures_owned_entry_edited_in_place(self):
        # The owned entry edited in place between
        # its descriptor binding and the capture
        # re-verification is still the owned inode:
        # capture completes instead of treating the
        # edit as a foreign replacement whose
        # recovery then rejects the edited entry.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        page = out / "eia-audit.md"
        page.write_bytes(b"owned page\n")
        expected = module._entry_id(page.stat())
        writer = os.open(page, os.O_RDWR)
        self.addCleanup(os.close, writer)
        real_replace = os.replace
        state = {"edited": False}

        def editing_replace(src, dst, *, src_dir_fd=None,
                            dst_dir_fd=None):
            result = real_replace(src, dst,
                                  src_dir_fd=src_dir_fd,
                                  dst_dir_fd=dst_dir_fd)
            caller = sys._getframe(1).f_code.co_name
            if not state["edited"] \
                    and caller == "_capture_owned":
                state["edited"] = True
                os.lseek(writer, 0, os.SEEK_END)
                os.write(writer, b"edited\n")
            return result

        dir_fd = os.open(out, os.O_RDONLY)
        try:
            with mock.patch.object(module.os, "replace",
                                   editing_replace):
                status, name = module._capture_owned(
                    dir_fd, "eia-audit.md", expected, "t")
        finally:
            os.close(dir_fd)
        self.assertTrue(state["edited"], state)
        self.assertEqual(status, "captured")
        self.assertEqual((out / name).read_bytes(),
                         b"owned page\nedited\n")

    def test_correction_at_final_unlink_survives_rewrite_and_retain_failure(self):
        # A correction landing at the final terminal
        # unlink, with both the copy rewrite and
        # descriptor retention forced to fail, must
        # still leave a verified predecessor name
        # holding the corrected bytes: a spare guard
        # bound before that unlink keeps the edited
        # inode named without depending on a write.
        # A successful retirement leaves exactly the
        # one retained predecessor name.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_retain = module._retain_backup_name
        state = {"unlinks": 0, "corrected": False,
                 "copy_id": None}

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
                if state["unlinks"] == 4 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def failing_write(fd, data):
            if state["corrected"] \
                    and state["copy_id"] is not None:
                bound = os.fstat(fd)
                if (bound.st_dev, bound.st_ino) \
                        == state["copy_id"]:
                    raise OSError(errno.ENOSPC,
                                  "simulated rewrite failure")
            return real_write(fd, data)

        def failing_retain(*args, **kwargs):
            if state["corrected"]:
                return None, None
            return real_retain(*args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                mock.patch.object(module, "_retain_backup_name",
                                  failing_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)
        bak = [n for n in os.listdir(self.page.parent)
               if n.startswith(".bak-")]
        self.assertEqual(bak, [kept.name])

    def test_spare_capture_receipt_path_is_synced(self):
        # The receipt names the retained predecessor
        # guard as the previous page backup: the
        # output folder is synced after the final
        # guard cleanup so the named path survives a
        # crash.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out_id = (self.page.parent.stat().st_dev,
                  self.page.parent.stat().st_ino)
        real_unlink = os.unlink
        real_fsync = os.fsync
        state = {"guard_unlinks": 0, "last_unlink_at": None,
                 "last_sync_at": None, "events": 0}

        def tracking_unlink(path, *, dir_fd=None):
            state["events"] += 1
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["guard_unlinks"] += 1
                state["last_unlink_at"] = state["events"]
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_fsync(fd):
            state["events"] += 1
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == out_id:
                state["last_sync_at"] = state["events"]
            return real_fsync(fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  tracking_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertGreater(state["guard_unlinks"], 0, state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertTrue(kept.is_file(), receipt)
        # The directory sync must follow the LAST
        # guard unlink: a sync recorded before a
        # later unlink does not land that unlink.
        self.assertIsNotNone(state["last_sync_at"], state)
        self.assertGreater(state["last_sync_at"],
                           state["last_unlink_at"], state)

    def test_page_edited_at_final_spare_unlink_withholds_receipt(self):
        # A peer edit of the canonical page landing
        # during the final guard cleanup unlink must
        # withhold the success receipt: the page,
        # folder, and retained backup are validated
        # after that cleanup, and the predecessor
        # stays reachable under the name the error
        # reports. The exit-4 payload distinguishes
        # the installed-but-unverified draft from a
        # refused write.
        import contextlib
        import io
        import re
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_unlink = os.unlink
        real_open = os.open
        state = {"guard_unlinks": 0, "edited": False}

        def editing_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["guard_unlinks"] += 1
                if state["guard_unlinks"] == 5 \
                        and not state["edited"]:
                    state["edited"] = True
                    peer_fd = real_open(
                        self.page, os.O_RDWR)
                    try:
                        os.lseek(peer_fd, 0, os.SEEK_SET)
                        os.write(peer_fd, b"peer edit\n")
                        os.ftruncate(peer_fd, 10)
                    finally:
                        os.close(peer_fd)
            return real_unlink(path, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  editing_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["edited"], state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        error = payload["error"]
        named = re.findall(r"kept as (\S+)", error)
        reachable = [n for n in named
                     if (self.page.parent / n).is_file()
                     and (self.page.parent / n).read_bytes()
                     == predecessor]
        self.assertTrue(reachable,
                        "error names no reachable predecessor")

    def test_correction_at_last_name_unlink_survives_rewrite_and_retain_failure(self):
        # The fifth drop_last_guard unlink is the one
        # that removes the predecessor inode's last
        # name on the old code: a correction landing
        # there, with both the copy rewrite and
        # descriptor retention forced to fail, must
        # still leave a verified predecessor name
        # holding the corrected bytes. The last name
        # is never dropped while the predecessor can
        # still change, so the boundary unlink runs
        # with a spare guard bound and the guard is
        # retained when the rewrite fails.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        editor_id = (os.fstat(editor).st_dev,
                     os.fstat(editor).st_ino)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_retain = module._retain_backup_name
        state = {"unlinks": 0, "corrected": False,
                 "corrected_at": None, "copy_id": None,
                 "boundary_id": None}

        def correcting_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
                if state["unlinks"] == 5 \
                        and not state["corrected"]:
                    try:
                        entry = os.stat(
                            path, dir_fd=dir_fd,
                            follow_symlinks=False)
                        state["boundary_id"] = (
                            entry.st_dev, entry.st_ino)
                    except OSError:
                        pass
                    state["corrected"] = True
                    state["corrected_at"] = state["unlinks"]
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_unlink(path, dir_fd=dir_fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def failing_write(fd, data):
            if state["corrected"] \
                    and state["copy_id"] is not None:
                bound = os.fstat(fd)
                if (bound.st_dev, bound.st_ino) \
                        == state["copy_id"]:
                    raise OSError(errno.ENOSPC,
                                  "simulated rewrite failure")
            return real_write(fd, data)

        def failing_retain(*args, **kwargs):
            if state["corrected"]:
                return None, None
            return real_retain(*args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  correcting_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                mock.patch.object(module, "_retain_backup_name",
                                  failing_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertEqual(state["corrected_at"], 5, state)
        self.assertEqual(state["boundary_id"], editor_id,
                         state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)
        bak = [n for n in os.listdir(self.page.parent)
               if n.startswith(".bak-")]
        self.assertEqual(bak, [kept.name])

    def test_copy_capture_kept_when_spare_link_fails(self):
        # When the spare copy link fails, the copy
        # capture must stay named as the retained
        # predecessor instead of being unlinked into
        # a success receipt with no backup.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        real_open = os.open
        real_link_fd = module._link_fd_into
        state = {"copy_id": None, "link_failed": False}

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def failing_link_fd(fd, page_name, dir_fd,
                            expected_id):
            if state["copy_id"] is not None \
                    and tuple(expected_id[:2]) \
                    == state["copy_id"]:
                state["link_failed"] = True
                return False
            return real_link_fd(fd, page_name, dir_fd,
                                expected_id)

        real_replace = os.replace

        def losing_replace(src, dst, *, src_dir_fd=None,
                           dst_dir_fd=None):
            # Force the guard drop onto its lost path
            # so retirement completes through the
            # verified copy capture, the branch whose
            # spare link this test fails.
            caller = sys._getframe(1).f_code.co_name
            if caller == "capture_guard":
                raise FileNotFoundError("simulated loss")
            return real_replace(src, dst,
                                src_dir_fd=src_dir_fd,
                                dst_dir_fd=dst_dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "replace",
                                  losing_replace), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_link_fd), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["link_failed"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), predecessor)

    def test_successful_retirement_receipt_names_retained_predecessor(self):
        # A successful retirement keeps a verified
        # predecessor name bound through the
        # post-drop checks and names it as the
        # receipt's previous_page_backup, instead of
        # dropping the last verified name before
        # those checks.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        predecessor = self.page.read_bytes()
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("previous_page_backup", receipt)
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), predecessor)
        bak = [n for n in os.listdir(self.page.parent)
               if n.startswith(".bak-")]
        self.assertEqual(bak, [kept.name])

    def test_legacy_registry_record_preserves_ambiguous_staging(self):
        # A registry record binding only (dev, ino)
        # cannot distinguish the recorded staging
        # instance from a substitute reusing the
        # inode number, so the sweep preserves the
        # entry instead of deleting it. A record
        # this tool writes binds the full entry
        # identity and still authorizes cleanup of
        # its own staging.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        staging = out / f".tmp-{tag}-0123456789ab.tmp"
        staging.write_bytes(b"participant file\n")
        st = staging.stat()
        (out / f".own-{tag}.tmp").write_text(
            f"# audit-page registry {tag}\n"
            f"{staging.name} {st.st_dev} {st.st_ino}\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertTrue(staging.is_file())
        self.assertEqual(staging.read_bytes(),
                         b"participant file\n")
        # The same staging recorded by this tool
        # (full entry identity, authenticated) is
        # still cleaned up by the next sweep.
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_add(
                dir_fd, tag, staging.name,
                module._entry_id(staging.stat()))
            entries = module._registry_read(
                dir_fd, tag, sweep=True)
        finally:
            os.close(dir_fd)
        self.assertEqual(
            entries.get(staging.name),
            module._entry_id(staging.stat()))
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertFalse(staging.exists())

    def test_unauthenticated_registry_grants_no_sweep_deletion(self):
        # A registry a workspace participant plants
        # carries the header and a full-identity
        # record, but no authentication under the
        # key held outside the output directory:
        # the sweep must not exercise the renderer's
        # deletion permissions on its behalf.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        staging = out / f".tmp-{tag}-0123456789ab.tmp"
        staging.write_bytes(b"participant file\n")
        st = staging.stat()
        (out / f".own-{tag}.tmp").write_text(
            f"# audit-page registry {tag}\n"
            f"{staging.name} {st.st_dev} {st.st_ino} "
            f"{st.st_size} {st.st_mtime_ns}\n")
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertTrue(staging.is_file())
        self.assertEqual(staging.read_bytes(),
                         b"participant file\n")

    def test_installed_unverified_error_carries_commit_disposition(self):
        # A post-install verification failure returns
        # exit 4 like a refused write, but the
        # payload distinguishes the two: the draft
        # was installed and failed final
        # verification, with the staged digest the
        # publisher reconciles the canonical path
        # against.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        real_unlink = os.unlink
        real_open = os.open
        state = {"copy_id": None, "copy_unlinks": 0,
                 "edited": False}

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def editing_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["copy_unlinks"] += 1
                if state["copy_unlinks"] == 5 \
                        and not state["edited"]:
                    state["edited"] = True
                    peer_fd = real_open(
                        self.page, os.O_RDWR)
                    try:
                        os.lseek(peer_fd, 0, os.SEEK_SET)
                        os.write(peer_fd, b"peer edit\n")
                        os.ftruncate(peer_fd, 10)
                    finally:
                        os.close(peer_fd)
            return real_unlink(path, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  editing_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["edited"], state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        # The pickup digest is the staged draft's:
        # the same inputs render the same draft the
        # first run committed, and it differs from
        # the peer-edited bytes now at the path.
        self.assertEqual(
            payload["page_sha256"],
            json.loads(first.stdout)["page_sha256"])
        self.assertNotEqual(
            payload["page_sha256"],
            hashlib.sha256(
                self.page.read_bytes()).hexdigest())

    def test_malformed_registry_mac_never_crashes(self):
        # A registry whose MAC trailer is not 64
        # lowercase hex (here non-ASCII) must be
        # rejected before compare_digest, which
        # raises TypeError on non-ASCII str: the
        # sweep treats the registry as unproven and
        # publication returns a structured result.
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        module = self._load_module()
        out = self.root / "audit-page"
        tag = module._scratch_tag("eia-audit.md")
        victim = out / f".tmp-{tag}-0123456789ab.tmp"
        victim.write_bytes(b"participant file\n")
        st = victim.stat()
        data = (f"# audit-page registry {tag}\n"
                f"{victim.name} {st.st_dev} {st.st_ino} "
                f"{st.st_size} {st.st_mtime_ns}\n").encode() \
            + "# mac ".encode() + "é".encode() * 64 + b"\n"
        (out / f".own-{tag}.tmp").write_bytes(data)
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            self.assertIsNone(
                module._registry_header_entries(
                    data, tag, dir_fd=dir_fd))
        finally:
            os.close(dir_fd)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertTrue(victim.is_file())

    def test_planted_registry_record_is_never_signed(self):
        # A headered but unsigned registry a
        # workspace writer plants must not gain
        # sweep authority from a normal staging
        # registration: only authenticated records
        # carry forward into the signed rewrite,
        # so the planted record stays unproven and
        # its file survives the next sweep too.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        victim = out / f".tmp-{tag}-0123456789ab.tmp"
        victim.write_bytes(b"participant file\n")
        st = victim.stat()
        (out / f".own-{tag}.tmp").write_text(
            f"# audit-page registry {tag}\n"
            f"{victim.name} {st.st_dev} {st.st_ino} "
            f"{st.st_size} {st.st_mtime_ns}\n")
        # A normal staging registration while the
        # planted registry sits in place (the
        # writer planted it after the sweep):
        # registering this call's own scratch must
        # not authenticate the planted record.
        own_scratch = out / f".tmp-{tag}-abcdef012345.tmp"
        own_scratch.write_bytes(b"staged page\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_add(
                dir_fd, tag, own_scratch.name,
                module._entry_id(own_scratch.stat()))
            entries = module._registry_read(
                dir_fd, tag, sweep=True)
        finally:
            os.close(dir_fd)
        self.assertIn(own_scratch.name, entries)
        self.assertNotIn(victim.name, entries)
        # The unproven occupant's bytes are
        # preserved verbatim: registering this
        # call's own scratch must not truncate
        # or rewrite the planted registry, and
        # the planted record line stays exactly
        # as planted (unproven, never signed).
        registry_bytes = (out / f".own-{tag}.tmp").read_bytes()
        self.assertTrue(registry_bytes.startswith(
            (f"# audit-page registry {tag}\n"
             f"{victim.name} {st.st_dev} {st.st_ino} "
             f"{st.st_size} {st.st_mtime_ns}\n").encode()))
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        self.assertTrue(victim.is_file())
        self.assertEqual(victim.read_bytes(),
                         b"participant file\n")

    def test_interrupted_fallback_sole_name_capture_is_carried(self):
        # An interrupted capture-and-link fallback
        # can leave the previous page under a
        # registered .trash- name as its only name,
        # canonical slot absent. The next run
        # carries that record-verified capture as
        # the previous page (publishing into the
        # slot and retaining the predecessor)
        # instead of treating the slot as a first
        # publication and stranding the capture.
        import contextlib
        import io
        from unittest import mock
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        module = self._load_module()
        out = self.root / "audit-page"
        tag = module._scratch_tag("eia-audit.md")
        published = self.page.read_bytes()
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        self.assertEqual(capture.stat().st_nlink, 1)
        self.plant_registry(out, tag, [capture.name])
        with mock.patch.dict(
                os.environ,
                {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(
                    module, "_link_fd_into",
                    return_value=False), \
                contextlib.redirect_stdout(
                    io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertEqual(code, 4, buf.getvalue())
        self.assertFalse(self.page.exists())
        self.assertEqual(capture.read_bytes(), published)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("previous_page_backup", receipt)
        self.assertEqual(
            Path(receipt["previous_page_backup"]).read_bytes(),
            published)
        self.assertEqual(self.page.read_bytes(), published)
        self.assertFalse(capture.exists())

    def test_final_recovery_revalidates_page_after_rewrite(self):
        # A predecessor correction landing during
        # the post-drop checks triggers the final
        # copy rewrite; a peer edit of the
        # canonical page during that rewrite must
        # withhold the success receipt: the page,
        # folder, and retained backup are
        # revalidated after the recovery.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        out_id = (self.page.parent.stat().st_dev,
                  self.page.parent.stat().st_ino)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_fsync = os.fsync
        state = {"unlinks": 0, "syncs": 0,
                 "corrected": False,
                 "copy_id": None, "copy_writes": 0,
                 "edited": False}

        def tracking_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
            return real_unlink(path, dir_fd=dir_fd)

        def correcting_fsync(fd):
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == out_id \
                    and state["unlinks"] >= 10:
                state["syncs"] += 1
                if state["syncs"] == 3 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_fsync(fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def editing_write(fd, data):
            if state["corrected"] \
                    and state["copy_id"] is not None:
                bound = os.fstat(fd)
                if (bound.st_dev, bound.st_ino) \
                        == state["copy_id"]:
                    state["copy_writes"] += 1
                    if state["copy_writes"] == 1 \
                            and not state["edited"]:
                        state["edited"] = True
                        peer_fd = real_open(
                            self.page, os.O_RDWR)
                        try:
                            os.lseek(peer_fd, 0, os.SEEK_SET)
                            real_write(peer_fd,
                                       b"peer edit\n")
                            os.ftruncate(peer_fd, 10)
                        finally:
                            os.close(peer_fd)
            return real_write(fd, data)

        real_retain = module._retain_backup_name

        def editing_retain(*args, **kwargs):
            # The final recovery retains the
            # corrected predecessor: a peer edit of
            # the canonical page landing during
            # that retention must be caught by the
            # revalidation that follows it.
            if state["corrected"] \
                    and not state["edited"]:
                state["edited"] = True
                peer_fd = real_open(
                    self.page, os.O_RDWR)
                try:
                    os.lseek(peer_fd, 0, os.SEEK_SET)
                    real_write(peer_fd, b"peer edit\n")
                    os.ftruncate(peer_fd, 10)
                finally:
                    os.close(peer_fd)
            return real_retain(*args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  editing_write), \
                mock.patch.object(module,
                                  "_retain_backup_name",
                                  editing_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertTrue(state["edited"], state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        kept = [n for n in os.listdir(self.page.parent)
                if (self.page.parent / n).is_file()
                and (self.page.parent / n).read_bytes()
                == correction]
        self.assertTrue(kept,
                        "correction retained nowhere")

    def test_late_retention_syncs_directory_before_receipt(self):
        # When the final recovery retains the
        # predecessor under a fresh .bak- name
        # (the copy rewrite failed), the output
        # directory is synced after that creation
        # so the receipt never names a recovery
        # entry whose creation is not durable.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        out_id = (self.page.parent.stat().st_dev,
                  self.page.parent.stat().st_ino)
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_link = os.link
        real_fsync = os.fsync
        state = {"unlinks": 0, "syncs": 0,
                 "corrected": False,
                 "copy_id": None, "copy_writes": 0,
                 "events": 0, "late_link_at": None,
                 "last_sync_at": None}

        def tracking_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
            return real_unlink(path, dir_fd=dir_fd)

        def correcting_fsync(fd):
            state["events"] += 1
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == out_id:
                state["last_sync_at"] = state["events"]
                if state["unlinks"] >= 10:
                    state["syncs"] += 1
                    if state["syncs"] == 3 \
                            and not state["corrected"]:
                        state["corrected"] = True
                        os.lseek(editor, 0, os.SEEK_SET)
                        real_write(editor, correction)
                        os.ftruncate(editor,
                                     len(correction))
            return real_fsync(fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        def failing_write(fd, data):
            if state["corrected"] \
                    and state["copy_id"] is not None:
                bound = os.fstat(fd)
                if (bound.st_dev, bound.st_ino) \
                        == state["copy_id"]:
                    state["copy_writes"] += 1
                    raise OSError(
                        errno.ENOSPC,
                        "simulated final rewrite failure")
            return real_write(fd, data)

        def tracking_link(src, dst, **kwargs):
            state["events"] += 1
            if state["corrected"] \
                    and isinstance(dst, str) \
                    and dst.startswith(".bak-"):
                state["late_link_at"] = state["events"]
            return real_link(src, dst, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module.os, "write",
                                  failing_write), \
                mock.patch.object(module.os, "link",
                                  tracking_link), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertIsNotNone(state["late_link_at"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        kept = Path(receipt["previous_page_backup"])
        self.assertEqual(kept.read_bytes(), correction)
        self.assertIsNotNone(state["last_sync_at"], state)
        self.assertGreater(state["last_sync_at"],
                           state["late_link_at"], state)

    def test_link_landed_but_unverified_reports_installed(self):
        # The first-publication link lands but its
        # post-link stat fails, so the install
        # reports failure with the draft already
        # at the canonical path: the exit-4
        # payload reports installed-but-unverified
        # with the pickup digest, not not_installed.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        real_stat = os.stat
        state = {"linked": False, "failed": False}

        def tracking_link(src, dst, **kwargs):
            result = real_link(src, dst, **kwargs)
            if str(dst) == "eia-audit.md":
                state["linked"] = True
            return result

        def failing_stat(path, **kwargs):
            if state["linked"] and not state["failed"] \
                    and path == "eia-audit.md" \
                    and kwargs.get("dir_fd") is not None:
                state["failed"] = True
                raise OSError(errno.EIO,
                              "simulated post-link stat failure")
            return real_stat(path, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "link",
                                  tracking_link), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["failed"], state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        self.assertTrue(self.page.is_file())
        self.assertEqual(
            payload["page_sha256"],
            hashlib.sha256(
                self.page.read_bytes()).hexdigest())
        self.assertEqual(payload["page"], str(self.page))

    def test_error_pickup_path_follows_moved_folder(self):
        # The output folder moves during the final
        # checks and a later check fails: the
        # exit-4 payload's pickup path names the
        # page in the moved folder, resolved from
        # the bound directory, not the stale
        # initial pathname.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        moved = self.root / "audit-page-moved"
        real_unlink = os.unlink
        real_open = os.open
        state = {"guard_unlinks": 0, "moved": False}

        def moving_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["guard_unlinks"] += 1
                if state["guard_unlinks"] == 5 \
                        and not state["moved"]:
                    state["moved"] = True
                    os.rename(self.page.parent, moved)
                    peer_fd = real_open(
                        moved / "eia-audit.md", os.O_RDWR)
                    try:
                        os.lseek(peer_fd, 0, os.SEEK_SET)
                        os.write(peer_fd, b"peer edit\n")
                        os.ftruncate(peer_fd, 10)
                    finally:
                        os.close(peer_fd)
            return real_unlink(path, dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  moving_unlink), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["moved"], state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        self.assertEqual(payload["page"],
                         str(moved / "eia-audit.md"))

    def test_stat_failure_after_link_reports_installed_unverified(self):
        # The descriptor link installs the staged
        # page, then the verification stats fail
        # (EIO): the page sits at the canonical
        # name, so the error payload must report
        # installed_unverified with the staged
        # digest, not not_installed. A peer
        # removal (FileNotFoundError) or a foreign
        # entry still reports not_installed.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        real_stat = os.stat
        state = {"linked": False, "page_stats": 0}

        def tracking_link(src, dst, *args, **kwargs):
            result = real_link(src, dst, *args, **kwargs)
            if dst == "eia-audit.md":
                state["linked"] = True
            return result

        def failing_stat(path, *args, **kwargs):
            if state["linked"] and path == "eia-audit.md" \
                    and kwargs.get("dir_fd") is not None:
                state["page_stats"] += 1
                if state["page_stats"] != 2:
                    raise OSError(errno.EIO,
                                  "simulated stat failure")
            return real_stat(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "link",
                                  tracking_link), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["linked"], state)
        self.assertGreaterEqual(state["page_stats"], 3, state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "installed_unverified")
        self.assertTrue(self.page.is_file())
        self.assertEqual(
            payload["page_sha256"],
            hashlib.sha256(self.page.read_bytes()).hexdigest())

    def _final_loop_setup(self, module):
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        correction = b"editor correction\n"
        editor = os.open(self.page, os.O_RDWR)
        self.addCleanup(os.close, editor)
        out_id = (self.page.parent.stat().st_dev,
                  self.page.parent.stat().st_ino)
        pred_st = os.fstat(editor)
        state = {"unlinks": 0, "syncs": 0,
                 "corrected": False, "copy_id": None,
                 "armed": False, "resolves": 0,
                 "acted": False}
        real_unlink = os.unlink
        real_open = os.open
        real_write = os.write
        real_fsync = os.fsync

        def tracking_unlink(path, *, dir_fd=None):
            caller = sys._getframe(1).f_code.co_name
            if caller == "drop_last_guard" \
                    and isinstance(path, str) \
                    and path.startswith(".trash-"):
                state["unlinks"] += 1
            return real_unlink(path, dir_fd=dir_fd)

        def correcting_fsync(fd):
            bound = os.fstat(fd)
            if (bound.st_dev, bound.st_ino) == out_id \
                    and state["unlinks"] >= 10:
                state["syncs"] += 1
                if state["syncs"] == 3 \
                        and not state["corrected"]:
                    state["corrected"] = True
                    os.lseek(editor, 0, os.SEEK_SET)
                    real_write(editor, correction)
                    os.ftruncate(editor, len(correction))
            return real_fsync(fd)

        def tracking_open(path, flags, mode=0o777, *,
                          dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if state["copy_id"] is None \
                    and isinstance(path, str) \
                    and path.startswith(".bak-") \
                    and flags & os.O_EXCL:
                bound = os.fstat(fd)
                state["copy_id"] = (bound.st_dev,
                                    bound.st_ino)
            return fd

        return (correction, editor,
                (pred_st.st_dev, pred_st.st_ino), state,
                tracking_unlink, correcting_fsync,
                tracking_open)

    def test_final_baseline_comes_from_snapshot_bytes(self):
        # A predecessor edit landing after the
        # final copy rewrite verified its snapshot
        # must not become the baseline: the loop
        # rewrites again, and the receipt's backup
        # holds the predecessor's current bytes.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        (correction, editor, pred_id, state,
         tracking_unlink, correcting_fsync,
         tracking_open) = self._final_loop_setup(module)
        second = b"second correction\n"
        real_link_into = module._link_fd_into
        real_retain = module._retain_backup_name
        real_write = os.write

        def failing_bak_link(fd, name, dir_fd,
                             expected_id):
            # Force the retained snapshot to be a
            # copy: the descriptor link for the
            # backup name fails, so retention
            # copies the predecessor bytes.
            if state["corrected"] \
                    and name.startswith(".bak-"):
                return False
            return real_link_into(fd, name, dir_fd,
                                  expected_id)

        def editing_retain(*args, **kwargs):
            result = real_retain(*args, **kwargs)
            if state["corrected"] and not state["acted"] \
                    and result[1] is not None \
                    and result[1] != pred_id:
                # The copy snapshot holds the first
                # correction; the predecessor moves
                # again before the baseline is set.
                state["acted"] = True
                os.lseek(editor, 0, os.SEEK_SET)
                real_write(editor, second)
                os.ftruncate(editor, len(second))
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_bak_link), \
                mock.patch.object(module,
                                  "_retain_backup_name",
                                  editing_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertTrue(state["acted"], state)
        self.assertEqual(code, 0, buf.getvalue())
        receipt = json.loads(buf.getvalue())
        self.assertEqual(
            Path(receipt["previous_page_backup"]).read_bytes(),
            second)

    def test_page_edit_during_final_resolution_withholds_receipt(self):
        # A peer edit of the canonical page
        # landing during the final folder
        # resolution must withhold the success
        # receipt: the page is revalidated after
        # the resolution before the pass accepts.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        (correction, editor, pred_id, state,
         tracking_unlink, correcting_fsync,
         tracking_open) = self._final_loop_setup(module)
        real_link_into = module._link_fd_into
        real_retain = module._retain_backup_name
        real_resolve = module._effective_dir_path
        real_open = os.open
        real_write = os.write

        def failing_bak_link(fd, name, dir_fd,
                             expected_id):
            if state["corrected"] \
                    and name.startswith(".bak-"):
                return False
            return real_link_into(fd, name, dir_fd,
                                  expected_id)

        def arming_retain(*args, **kwargs):
            result = real_retain(*args, **kwargs)
            if state["corrected"]:
                state["armed"] = True
            return result

        def editing_resolve(dir_fd, fallback):
            result = real_resolve(dir_fd, fallback)
            if state["armed"] and not state["acted"]:
                state["acted"] = True
                peer_fd = real_open(self.page, os.O_RDWR)
                try:
                    os.lseek(peer_fd, 0, os.SEEK_SET)
                    real_write(peer_fd, b"peer edit\n")
                    os.ftruncate(peer_fd, 10)
                finally:
                    os.close(peer_fd)
            return result

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_bak_link), \
                mock.patch.object(module,
                                  "_retain_backup_name",
                                  arming_retain), \
                mock.patch.object(module,
                                  "_effective_dir_path",
                                  editing_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertTrue(state["acted"], state)
        self.assertEqual(code, 4, buf.getvalue())

    def test_folder_move_during_final_hash_withholds_receipt(self):
        # A folder rename landing during the
        # final predecessor hash must withhold
        # the success receipt: the folder is
        # revalidated after the hash before the
        # pass accepts, so the receipt never
        # names the stale path.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        (correction, editor, pred_id, state,
         tracking_unlink, correcting_fsync,
         tracking_open) = self._final_loop_setup(module)
        real_hash = module._hash_fd
        real_resolve = module._effective_dir_path
        out = self.root / "audit-page"
        moved = self.root / "audit-page-moved"

        real_link_into = module._link_fd_into
        real_retain = module._retain_backup_name

        def failing_bak_link(fd, name, dir_fd,
                             expected_id):
            if state["corrected"] \
                    and name.startswith(".bak-"):
                return False
            return real_link_into(fd, name, dir_fd,
                                  expected_id)

        def arming_retain(*args, **kwargs):
            result = real_retain(*args, **kwargs)
            if state["corrected"]:
                state["armed"] = True
            return result

        def moving_hash(fd):
            digest = real_hash(fd)
            bound = os.fstat(fd)
            if state["armed"] and state["resolves"] >= 1 \
                    and (bound.st_dev, bound.st_ino) \
                    == pred_id and not state["acted"]:
                state["acted"] = True
                os.rename(out, moved)
            return digest

        def counting_resolve(dir_fd, fallback):
            if state["armed"]:
                state["resolves"] += 1
            return real_resolve(dir_fd, fallback)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                mock.patch.object(module.os, "open",
                                  tracking_open), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_bak_link), \
                mock.patch.object(module,
                                  "_retain_backup_name",
                                  arming_retain), \
                mock.patch.object(module, "_hash_fd",
                                  moving_hash), \
                mock.patch.object(module,
                                  "_effective_dir_path",
                                  counting_resolve), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertTrue(state["acted"], state)
        self.assertEqual(code, 4, buf.getvalue())


    def test_registry_rewrite_write_failure_keeps_prior_registry(self):
        # A rewrite whose replacement write fails
        # must leave the proven registry byte-for-byte
        # intact: truncating first and swallowing the
        # OSError leaves an incomplete registry the
        # next run refuses, stranding the scratch it
        # recorded.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {first.name: first_id})

            def failing_write(fd, data):
                raise OSError("simulated write failure")

            with mock.patch.object(module.os, "write",
                                   failing_write):
                module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertEqual(registry.read_bytes(), before)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {first.name: first_id})
        finally:
            os.close(dir_fd)

    def test_registry_rewrite_install_failure_restores_prior(self):
        # The replacement is staged and verified, but
        # installing it fails (the atomic exchange is
        # unavailable, so no name swap may destroy
        # the occupant): the proven prior registry
        # must survive byte-for-byte — never
        # truncated in place — and the failure must
        # reach the caller instead of being
        # swallowed.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            with mock.patch.object(
                    module, "_registry_exchange",
                    lambda *a, **k: False):
                result = module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
                added = module._registry_add(
                    dir_fd, tag, second.name, second_id)
            self.assertIs(result, False)
            self.assertIs(added, False)
            self.assertEqual(registry.read_bytes(), before)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {first.name: first_id})
        finally:
            os.close(dir_fd)

    def test_registry_add_falls_back_when_tmpfile_rejected(self):
        # A filesystem that rejects O_TMPFILE must not
        # silently drop the registry rewrite: the
        # replacement is staged in a named O_EXCL
        # temporary instead, and the record lands.
        import errno
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            real_open = os.open

            def no_tmpfile(path, flags, *args, **kwargs):
                if flags & getattr(os, "O_TMPFILE", 0):
                    raise OSError(errno.EINVAL,
                                  "no O_TMPFILE here")
                return real_open(path, flags, *args, **kwargs)

            with mock.patch.object(module.os, "open",
                                   no_tmpfile):
                added = module._registry_add(
                    dir_fd, tag, first.name, first_id)
            self.assertIs(added, True)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {first.name: first_id})
        finally:
            os.close(dir_fd)

    def test_registry_retirement_never_unlinks_swapped_occupant(self):
        # Retiring an owned, empty registry must bind
        # the removal to the authenticated occupant:
        # a peer that swaps a foreign file onto the
        # registry pathname after the tool's check
        # keeps its file; the tool removes only the
        # occupant it captured and re-verified.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            real_unlink = os.unlink
            real_replace = os.replace
            state = {"swapped": False}

            def plant_foreign():
                fd = real_open_foreign()
                os.write(fd, b"foreign occupant\n")
                os.close(fd)

            def real_open_foreign():
                return os.open(
                    registry.name,
                    os.O_CREAT | os.O_WRONLY | os.O_EXCL,
                    0o600, dir_fd=dir_fd)

            def swapping_unlink(path, *args, **kwargs):
                if path == registry.name \
                        and not state["swapped"]:
                    state["swapped"] = True
                    real_unlink(path, *args, **kwargs)
                    plant_foreign()
                return real_unlink(path, *args, **kwargs)

            def swapping_replace(src, dst, *args, **kwargs):
                result = real_replace(src, dst, *args,
                                      **kwargs)
                if src == registry.name \
                        and not state["swapped"]:
                    state["swapped"] = True
                    plant_foreign()
                return result

            with mock.patch.object(module.os, "unlink",
                                   swapping_unlink), \
                    mock.patch.object(module.os, "replace",
                                      swapping_replace):
                module._registry_rewrite(dir_fd, tag, {})
            self.assertTrue(state["swapped"])
            self.assertTrue(registry.is_file())
            self.assertEqual(registry.read_bytes(),
                             b"foreign occupant\n")
        finally:
            os.close(dir_fd)

    def test_write_failure_names_only_revalidated_unresolved(self):
        # Publication fails after the vacant-slot
        # sweep collected an edited capture, and the
        # capture is removed before the failure is
        # reported: the error payload must not name
        # a path that no longer holds the collected
        # capture.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.page.parent
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        self.plant_registry(out, tag, [capture.name])
        capture.write_bytes(
            capture.read_bytes() + b"publisher correction\n")
        state = {"fired": False}
        real_link_into = module._link_fd_into
        real_publish = module._publish_replacement

        def removing_link_into(fd, name, dir_fd,
                               expected_id):
            if name == "eia-audit.md" and not state["fired"]:
                state["fired"] = True
                os.unlink(capture.name, dir_fd=dir_fd)
                raise OSError("simulated publish failure")
            return real_link_into(fd, name, dir_fd,
                                  expected_id)

        def removing_publish(*args, **kwargs):
            if not state["fired"]:
                state["fired"] = True
                dir_fd = args[0]
                os.unlink(capture.name, dir_fd=dir_fd)
                raise OSError("simulated publish failure")
            return real_publish(*args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT":
                              str(self.root)}), \
                mock.patch.object(module, "_link_fd_into",
                                  removing_link_into), \
                mock.patch.object(
                    module, "_publish_replacement",
                    removing_publish), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["fired"])
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertNotIn(str(capture),
                         payload.get("unresolved_captures",
                                     []))

    def test_registry_rewrite_short_writes_complete_the_replacement(self):
        # A write that accepts only a few bytes per
        # call must still produce the complete
        # replacement registry: the write count is
        # looped over and the installed bytes are
        # verified, never a single unchecked write
        # after truncation.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            real_write = os.write

            def short_write(fd, data):
                return real_write(fd, bytes(data[:3]))

            with mock.patch.object(module.os, "write",
                                   short_write):
                module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {second.name: second_id})
        finally:
            os.close(dir_fd)

    def test_registry_append_separates_unterminated_record(self):
        # A headered registry whose last record has
        # no trailing newline still parses; appending
        # an authenticated segment must separate it
        # with a newline instead of joining it to
        # that record, which would make the whole
        # file unparseable and strand this run's
        # records. The occupant's bytes are preserved
        # exactly, only the separator is added.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            planted = (
                f"# audit-page registry {tag}\n"
                f"{first.name} "
                + " ".join(str(part) for part in first_id)
            ).encode("utf-8")
            registry = out / module._registry_name(tag)
            registry.write_bytes(planted)
            module._registry_add(dir_fd, tag, second.name,
                                 second_id)
            data = registry.read_bytes()
            self.assertTrue(
                data.startswith(planted + b"\n"), data)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {second.name: second_id})
        finally:
            os.close(dir_fd)

    def test_stat_failure_then_peer_removal_reports_not_installed(self):
        # The verification stat after the descriptor
        # link fails (EIO), so the disposition is
        # conservatively installed_unverified; the
        # handler's immediate recheck then proves
        # the canonical entry is gone (a peer
        # removed it), so the payload must clear the
        # flag and report not_installed instead of
        # carrying pickup metadata for a page that
        # is not there.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        real_stat = os.stat
        real_unlink = os.unlink
        state = {"linked": False, "page_stats": 0}

        def tracking_link(src, dst, *args, **kwargs):
            result = real_link(src, dst, *args, **kwargs)
            if dst == "eia-audit.md":
                state["linked"] = True
            return result

        def failing_stat(path, *args, **kwargs):
            if state["linked"] and path == "eia-audit.md" \
                    and kwargs.get("dir_fd") is not None:
                state["page_stats"] += 1
                if state["page_stats"] in (1, 3):
                    raise OSError(errno.EIO,
                                  "simulated stat failure")
                if state["page_stats"] == 4:
                    real_unlink(path,
                                dir_fd=kwargs["dir_fd"])
            return real_stat(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "link",
                                  tracking_link), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["linked"], state)
        self.assertGreaterEqual(state["page_stats"], 4, state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "not_installed")
        self.assertNotIn("page_sha256", payload)
        self.assertFalse(self.page.exists())

    def test_stat_failure_then_foreign_entry_reports_not_installed(self):
        # Same conservative flag after an EIO
        # verification stat, but the handler's
        # recheck finds a foreign inode at the
        # canonical name: the staged page is not
        # installed there, so the disposition must
        # clear to not_installed.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        real_link = os.link
        real_stat = os.stat
        state = {"linked": False, "page_stats": 0}

        def tracking_link(src, dst, *args, **kwargs):
            result = real_link(src, dst, *args, **kwargs)
            if dst == "eia-audit.md":
                state["linked"] = True
            return result

        def failing_stat(path, *args, **kwargs):
            if state["linked"] and path == "eia-audit.md" \
                    and kwargs.get("dir_fd") is not None:
                state["page_stats"] += 1
                if state["page_stats"] in (1, 3):
                    raise OSError(errno.EIO,
                                  "simulated stat failure")
                if state["page_stats"] == 4:
                    dir_fd = kwargs["dir_fd"]
                    os.unlink(path, dir_fd=dir_fd)
                    fd = os.open(
                        path,
                        os.O_CREAT | os.O_WRONLY | os.O_EXCL,
                        0o600, dir_fd=dir_fd)
                    os.write(fd, b"foreign page\n")
                    os.close(fd)
            return real_stat(path, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "link",
                                  tracking_link), \
                mock.patch.object(module.os, "stat",
                                  failing_stat), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["linked"], state)
        self.assertGreaterEqual(state["page_stats"], 4, state)
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["commit_disposition"],
                         "not_installed")
        self.assertNotIn("page_sha256", payload)

    def test_retry_reports_unresolved_edited_capture_without_restoring_it(self):
        # A run interrupted inside capture-and-link
        # leaves the canonical slot empty with the
        # predecessor captured under a sole .trash-
        # name; a publisher correction then edits
        # that capture, so it no longer verifies as
        # the previous page. The retry must not
        # restore the possibly withdrawn page to
        # the canonical slot, but its receipt must
        # name the unresolved capture so the
        # preserved recovery work can be reconciled
        # manually instead of being stranded
        # silently.
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.page.parent
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        # Register before the correction, as an
        # interrupted publication would: the registry
        # records the pre-edit size and mtime, so the
        # edit makes the capture fail the deletion-
        # authorization match. The retry must still
        # name it unresolved without restoring or
        # deleting it.
        self.plant_registry(out, tag, [capture.name])
        edited = capture.read_bytes() + b"publisher correction\n"
        capture.write_bytes(edited)
        second = self.run_tool("eia-audit")
        self.assertEqual(second.returncode, 0,
                         second.stdout + second.stderr)
        receipt = json.loads(second.stdout)
        self.assertIn("unresolved_captures", receipt)
        self.assertEqual(receipt["unresolved_captures"],
                         [str(capture)])
        # The capture is reported, not restored: the
        # canonical slot holds the new draft and the
        # edited capture keeps its bytes under its
        # own name.
        self.assertTrue(capture.is_file())
        self.assertEqual(capture.read_bytes(), edited)
        self.assertNotEqual(self.page.read_bytes(), edited)
        self.assertEqual(
            receipt["page_sha256"],
            hashlib.sha256(self.page.read_bytes()).hexdigest())

    def test_retained_copy_hash_open_is_nonblocking(self):
        # The copied retention's baseline hash opens
        # the retained copy by name after
        # publication: a writerless FIFO substituted
        # at that name must fail the identity check,
        # not block the open waiting for a writer.
        # The first read open of the retained copy
        # after its retention must carry O_NONBLOCK.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        (correction, editor, pred_id, state,
         tracking_unlink, correcting_fsync,
         tracking_open) = self._final_loop_setup(module)
        real_link_into = module._link_fd_into
        real_retain = module._retain_backup_name
        real_open = os.open
        seen = {"armed_name": None, "flags": None}

        def failing_bak_link(fd, name, dir_fd,
                             expected_id):
            if state["corrected"] \
                    and name.startswith(".bak-"):
                return False
            return real_link_into(fd, name, dir_fd,
                                  expected_id)

        def arming_retain(*args, **kwargs):
            result = real_retain(*args, **kwargs)
            if state["corrected"] \
                    and seen["armed_name"] is None \
                    and result[0] is not None \
                    and result[1] is not None \
                    and result[1] != pred_id:
                seen["armed_name"] = result[0]
            return result

        def recording_open(path, flags, mode=0o777, *,
                           dir_fd=None):
            if seen["armed_name"] is not None \
                    and seen["flags"] is None \
                    and path == seen["armed_name"] \
                    and flags & os.O_ACCMODE == os.O_RDONLY \
                    and not flags & os.O_EXCL:
                seen["flags"] = flags
                if not flags & os.O_NONBLOCK:
                    raise AssertionError(
                        "retained-copy hash open lost "
                        "O_NONBLOCK")
            return tracking_open(path, flags, mode,
                                 dir_fd=dir_fd)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT": str(self.root)}), \
                mock.patch.object(module.os, "unlink",
                                  tracking_unlink), \
                mock.patch.object(module.os, "fsync",
                                  correcting_fsync), \
                mock.patch.object(module.os, "open",
                                  recording_open), \
                mock.patch.object(module, "_link_fd_into",
                                  failing_bak_link), \
                mock.patch.object(module,
                                  "_retain_backup_name",
                                  arming_retain), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["corrected"], state)
        self.assertIsNotNone(seen["armed_name"], seen)
        self.assertIsNotNone(seen["flags"], seen)
        self.assertTrue(seen["flags"] & os.O_NONBLOCK)
        self.assertEqual(code, 0, buf.getvalue())

    def test_registry_add_evidence_registry_records_nothing(self):
        # When the registry pathname holds a verified
        # input, _registry_add writes no record, so it
        # must not report success: _capture_owned frees
        # the destination name on a True result, and an
        # interruption would strand the capture with no
        # registry record for the retry to discover.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        registry = out / module._registry_name(tag)
        registry.write_text("verified evidence\n")
        scratch = out / f".tmp-{tag}-abcdef012345.tmp"
        scratch.write_text("scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            evidence_id = module._stat_id(os.stat(
                registry.name, dir_fd=dir_fd,
                follow_symlinks=False))
            scratch_id = module._entry_id(os.stat(
                scratch.name, dir_fd=dir_fd,
                follow_symlinks=False))
            added = module._registry_add(
                dir_fd, tag, scratch.name, scratch_id,
                {evidence_id})
            self.assertIs(added, False)
            self.assertEqual(registry.read_text(),
                             "verified evidence\n")
        finally:
            os.close(dir_fd)

    def test_drop_staging_never_unlinks_substituted_entry(self):
        # The staging cleanup must capture the entry
        # under a fresh name and verify it there: a
        # same-UID writer that swaps the staging name
        # after a pathname check must not have its
        # entry deleted by the cleanup unlink.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        staging = out / f".tmp-{tag}-abcdef012345.tmp"
        staging.write_text("ours\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            staging_id = module._stat_id(os.stat(
                staging.name, dir_fd=dir_fd,
                follow_symlinks=False))
            real_stat = os.stat
            state = {"swapped": False}

            def swapping_stat(path, *args, **kwargs):
                st = real_stat(path, *args, **kwargs)
                if path == staging.name \
                        and not state["swapped"]:
                    state["swapped"] = True
                    os.unlink(staging.name, dir_fd=dir_fd)
                    staging.write_text("foreign\n")
                return st

            with mock.patch.object(module.os, "stat",
                                   swapping_stat):
                module._registry_drop_staging(
                    dir_fd, staging.name, staging_id)
            if state["swapped"]:
                self.assertTrue(staging.is_file())
                self.assertEqual(staging.read_text(),
                                 "foreign\n")
            else:
                self.assertFalse(staging.exists())
        finally:
            os.close(dir_fd)

    def test_registry_rewrite_fsync_failure_keeps_prior(self):
        # A staging fsync failure means the verified
        # replacement may not be durable; the rewrite
        # must fail without installing it, and the
        # named staging file must not be left behind.
        import errno
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            real_open = os.open

            def no_tmpfile(path, flags, *args, **kwargs):
                if flags & getattr(os, "O_TMPFILE", 0):
                    raise OSError(errno.EINVAL,
                                  "no O_TMPFILE here")
                return real_open(path, flags, *args,
                                 **kwargs)

            def failing_fsync(fd):
                raise OSError("simulated fsync failure")

            with mock.patch.object(module.os, "open",
                                   no_tmpfile), \
                    mock.patch.object(module.os, "fsync",
                                      failing_fsync):
                result = module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertIs(result, False)
            self.assertEqual(registry.read_bytes(), before)
            leftovers = [p.name for p in out.iterdir()
                         if p.name.startswith(".tmp-")
                         and p.name not in (first.name,
                                            second.name)]
            self.assertEqual(leftovers, [])
        finally:
            os.close(dir_fd)

    def test_registry_rewrite_short_staging_write_cleans_up(self):
        # A named staging file whose write lands short
        # must be removed on the failure exit: it is
        # neither registered nor swept later.
        import errno
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            real_open = os.open
            real_write = os.write

            def no_tmpfile(path, flags, *args, **kwargs):
                if flags & getattr(os, "O_TMPFILE", 0):
                    raise OSError(errno.EINVAL,
                                  "no O_TMPFILE here")
                return real_open(path, flags, *args,
                                 **kwargs)

            def swallowing_write(fd, data):
                if len(data) > 64:
                    return len(data)
                return real_write(fd, data)

            with mock.patch.object(module.os, "open",
                                   no_tmpfile), \
                    mock.patch.object(module.os, "write",
                                      swallowing_write):
                result = module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertIs(result, False)
            self.assertEqual(registry.read_bytes(), before)
            leftovers = [p.name for p in out.iterdir()
                         if p.name.startswith(".tmp-")
                         and p.name not in (first.name,
                                            second.name)]
            self.assertEqual(leftovers, [])
        finally:
            os.close(dir_fd)

    def test_registry_install_never_displaces_unverified(self):
        # Installing the verified replacement must
        # preserve whatever the install displaces: a
        # peer occupant swapped onto the registry
        # pathname, or a substituted staging entry,
        # must leave the prior generation (or the
        # peer's entry) intact instead of being
        # overwritten by unchecked bytes.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            real_exchange = module._registry_exchange
            state = {"swapped": False}

            def swapping_exchange(fd, name_a, name_b):
                if not state["swapped"]:
                    state["swapped"] = True
                    os.unlink(registry.name,
                              dir_fd=dir_fd)
                    registry.write_text("peer bytes\n")
                return real_exchange(fd, name_a, name_b)

            with mock.patch.object(
                    module, "_registry_exchange",
                    swapping_exchange):
                result = module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertTrue(state["swapped"])
            self.assertIs(result, False)
            self.assertEqual(registry.read_text(),
                             "peer bytes\n")
            self.assertNotEqual(registry.read_bytes(),
                                before)
        finally:
            os.close(dir_fd)

    def test_registry_install_rejects_substituted_staging(self):
        # A staging entry substituted after readback
        # must not be installed: the prior registry
        # generation stays byte-for-byte intact.
        from unittest import mock
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        first = out / f".tmp-{tag}-abcdef012345.tmp"
        first.write_text("first scratch\n")
        second = out / f".tmp-{tag}-012345abcdef.tmp"
        second.write_text("second scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            first_id = module._entry_id(os.stat(
                first.name, dir_fd=dir_fd,
                follow_symlinks=False))
            second_id = module._entry_id(os.stat(
                second.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag, first.name,
                                 first_id)
            registry = out / module._registry_name(tag)
            before = registry.read_bytes()
            real_exchange = module._registry_exchange
            state = {"swapped": False}

            def swapping_exchange(fd, name_a, name_b):
                if not state["swapped"]:
                    state["swapped"] = True
                    staging = out / name_a
                    os.unlink(name_a, dir_fd=dir_fd)
                    staging.write_text("unchecked\n")
                return real_exchange(fd, name_a, name_b)

            with mock.patch.object(
                    module, "_registry_exchange",
                    swapping_exchange):
                result = module._registry_rewrite(
                    dir_fd, tag, {second.name: second_id})
            self.assertTrue(state["swapped"])
            self.assertIs(result, False)
            self.assertEqual(registry.read_bytes(), before)
        finally:
            os.close(dir_fd)

    def test_prune_keeps_reporting_record_for_edited_capture(self):
        # A capture edited after registration no
        # longer matches its recorded size/mtime, so
        # it must never be deleted or auto-restored —
        # but its record is the only reporting state
        # naming it for manual reconciliation, and
        # pruning must keep that record across
        # retries instead of stranding the capture.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        capture.write_text("predecessor\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            capture_id = module._entry_id(os.stat(
                capture.name, dir_fd=dir_fd,
                follow_symlinks=False))
            module._registry_add(dir_fd, tag,
                                 capture.name, capture_id)
            capture.write_text(
                "predecessor\npublisher correction\n")
            module._registry_prune(dir_fd, tag)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {capture.name: capture_id})
            module._registry_prune(dir_fd, tag)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {capture.name: capture_id})
            self.assertTrue(capture.is_file())
        finally:
            os.close(dir_fd)

    def test_header_only_registry_is_not_adopted_or_retired(self):
        # An existing header-only file carries no
        # authenticated segment, so nothing proves
        # this tool created it: it must not be
        # retired as an owned empty registry, and
        # new records register in their own
        # authenticated segment after its bytes.
        module = self._load_module()
        out = self.root / "audit-page"
        out.mkdir()
        tag = module._scratch_tag("eia-audit.md")
        registry = out / module._registry_name(tag)
        header = f"# audit-page registry {tag}\n"
        registry.write_text(header)
        scratch = out / f".tmp-{tag}-abcdef012345.tmp"
        scratch.write_text("scratch\n")
        dir_fd = os.open(out, os.O_RDONLY)
        try:
            module._registry_rewrite(dir_fd, tag, {})
            self.assertTrue(registry.is_file())
            self.assertEqual(registry.read_text(), header)
            scratch_id = module._entry_id(os.stat(
                scratch.name, dir_fd=dir_fd,
                follow_symlinks=False))
            added = module._registry_add(
                dir_fd, tag, scratch.name, scratch_id)
            self.assertIs(added, True)
            self.assertEqual(
                module._registry_read(dir_fd, tag,
                                      sweep=True),
                {scratch.name: scratch_id})
        finally:
            os.close(dir_fd)

    def test_two_retries_keep_reporting_unresolved_capture(self):
        # The unresolved-capture handoff must survive
        # failed retries: each failed retry's registry
        # rewrite must not drop the edited capture's
        # record, or the next retry strands the
        # preserved correction unnamed while the
        # canonical slot stays empty.
        import contextlib
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.page.parent
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        self.plant_registry(out, tag, [capture.name])
        capture.write_bytes(
            capture.read_bytes() + b"publisher correction\n")

        def failing_publish(*args, **kwargs):
            raise OSError("simulated publish failure")

        def failing_link_into(fd, name, dir_fd,
                               expected_id):
            raise OSError("simulated publish failure")

        for _ in range(2):
            with mock.patch.dict(os.environ,
                                 {"AUDIT_PAGE_WORK_ROOT":
                                  str(self.root)}), \
                    mock.patch.object(
                        module, "_publish_replacement",
                        failing_publish), \
                    mock.patch.object(
                        module, "_link_fd_into",
                        failing_link_into), \
                    contextlib.redirect_stdout(
                        io.StringIO()) as buf:
                code = module.main(["run.py", "eia-audit"])
            self.assertEqual(code, 4, buf.getvalue())
            payload = json.loads(buf.getvalue())
            self.assertEqual(
                payload.get("unresolved_captures"),
                [str(capture)])
            self.assertTrue(capture.is_file())
            self.assertFalse(self.page.exists())
        result = self.run_tool("eia-audit")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt.get("unresolved_captures"),
                         [str(capture)])

    def test_staging_creation_failure_names_unresolved(self):
        # A page-temp creation failure (ENOSPC)
        # happens before the publication try block,
        # but the error payload must still name the
        # unresolved captures the sweep collected,
        # revalidated while the directory descriptor
        # is open.
        import contextlib
        import errno
        import io
        from unittest import mock
        module = self._load_module()
        first = self.run_tool("eia-audit")
        self.assertEqual(first.returncode, 0,
                         first.stdout + first.stderr)
        out = self.page.parent
        tag = module._scratch_tag("eia-audit.md")
        capture = out / f".trash-{tag}-abcdef012345.tmp"
        os.rename(self.page, capture)
        self.plant_registry(out, tag, [capture.name])
        capture.write_bytes(
            capture.read_bytes() + b"publisher correction\n")
        real_open = os.open
        state = {"fired": False}

        def enospc_open(path, flags, *args, **kwargs):
            if isinstance(path, str) \
                    and path.startswith(".tmp-") \
                    and flags & os.O_CREAT \
                    and flags & os.O_EXCL \
                    and not state["fired"]:
                state["fired"] = True
                raise OSError(errno.ENOSPC,
                              "simulated ENOSPC")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.dict(os.environ,
                             {"AUDIT_PAGE_WORK_ROOT":
                              str(self.root)}), \
                mock.patch.object(module.os, "open",
                                  enospc_open), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            code = module.main(["run.py", "eia-audit"])
        self.assertTrue(state["fired"])
        self.assertEqual(code, 4, buf.getvalue())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload.get("unresolved_captures"),
                         [str(capture)])


if __name__ == "__main__":
    unittest.main()
