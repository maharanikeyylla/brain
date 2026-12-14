"""Tests for home/tools/check-offer/run.py (issue #843).

The tool is loaded from source, never imported as a module: its folder
name has a dash. The pass test runs the checker against the shipped page
and README in this checkout; the fail tests run it against copies in a
temporary directory with one required piece removed.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "check-offer" / "run.py"

_spec = importlib.util.spec_from_file_location("check_offer", TOOL)
check_offer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_offer)


class CheckOfferTest(unittest.TestCase):
    def test_passes_on_the_shipped_page(self):
        ok, missing = check_offer.check_offer(REPO / "docs" / "offer.md", REPO / "README.md")
        self.assertTrue(ok, missing)
        self.assertEqual(missing, [])

    def _copy_page(self, tmp, remove):
        page = (REPO / "docs" / "offer.md").read_text(encoding="utf-8")
        self.assertIn(remove, page)
        copy = Path(tmp) / "offer.md"
        copy.write_text(page.replace(remove, "REMOVED\n"), encoding="utf-8")
        readme = Path(tmp) / "README.md"
        shutil.copy(REPO / "README.md", readme)
        return copy, readme

    def test_fails_when_a_required_section_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Sample report")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("Sample report" in m for m in missing), missing)

    def test_a_demoted_or_renamed_heading_is_not_the_required_section(self):
        # "## Price" as a substring matches "### Price" and "## Prices";
        # neither is the required level-2 Price section.
        for renamed in ("### Price", "## Prices and fees"):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(page.read_text(encoding="utf-8").replace("REMOVED", renamed),
                                encoding="utf-8")
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, renamed)
                self.assertTrue(any("Price" in m for m in missing), missing)

    def test_a_section_inside_a_code_block_is_not_the_required_section(self):
        # "## Price" inside a fenced code block is an example, not the
        # required level-2 Price section.
        for fence in ("```", "~~~"):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(page.read_text(encoding="utf-8").replace(
                    "REMOVED", f"{fence}\n## Price\n{fence}\n"), encoding="utf-8")
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, fence)
                self.assertTrue(any("Price" in m for m in missing), missing)

    def test_an_inline_backtick_span_does_not_open_a_code_block(self):
        # CommonMark 0.31.2 section 4.5: a backtick fence's info string
        # must not contain a backtick, so a line like ```example``` is
        # inline code, not a fence opener; the real sections after it
        # still count.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(page.read_text(encoding="utf-8").replace(
                "REMOVED", "```example```\n## Price\n"), encoding="utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

    def test_a_shorter_fence_does_not_close_a_longer_block(self):
        # A four-backtick block closes only on a fence at least four
        # backticks long; a three-backtick line inside it is content,
        # so the real section after the block still counts.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(page.read_text(encoding="utf-8").replace(
                "REMOVED", "````\n```\n````\n## Price\n"), encoding="utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

    def test_fails_when_the_order_prefix_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "[order]")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("[order]" in m for m in missing), missing)

    def test_fails_when_the_requests_only_line_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "Taking requests, not payment")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("Taking requests" in m for m in missing), missing)

    def test_fails_when_the_readme_link_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            text = (REPO / "README.md").read_text(encoding="utf-8")
            self.assertIn("docs/offer.md", text)
            readme.write_text(text.replace("docs/offer.md", "docs/nope.md"), encoding="utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("README" in m for m in missing), missing)

    def test_a_page_or_readme_that_is_not_utf8_is_a_missing_answer_not_a_crash(self):
        # read_text raises UnicodeDecodeError (a ValueError, not OSError) on
        # bytes that are not UTF-8; the tool promises one JSON object and
        # exit 1 when anything is missing, never a traceback.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            page.write_bytes(b"\xff\xfe not utf-8")
            readme = Path(tmp) / "README.md"
            shutil.copy(REPO / "README.md", readme)
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("cannot read offer page" in m for m in missing), missing)
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme.write_bytes(b"\xff\xfe not utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("cannot read README" in m for m in missing), missing)

    def test_a_flag_named_twice_is_refused_not_the_last_one(self):
        # --page a --page b used to check b and say nothing: the first
        # value was discarded, so a call that named two pages (or two
        # READMEs) got one of them silently.
        for argv in (("--page", "a.md", "--page", "b.md"),
                     ("--readme", "a.md", "--readme", "b.md")):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = check_offer.main(list(argv))
                self.assertEqual(code, 1)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("given twice", err.getvalue())

    def test_the_sample_report_labels_add_up_to_its_records(self):
        import re
        page = (REPO / "docs" / "offer.md").read_text(encoding="utf-8")
        sample = page.split("## Sample report", 1)[1].split("## How to order", 1)[0]
        total = int(re.search(r"Dataset: ([\d,]+) records", sample).group(1).replace(",", ""))
        line = re.search(r"- Labels: (.+)", sample).group(1)
        counts = [int(n) for n in re.findall(r"(?:`\w+`|no label) (\d+) \(", line)]
        self.assertEqual(sum(counts), total, line)
        # A fix that names N unlabelled records needs the labels line to show them.
        for n in re.findall(r"(\d+) records (?:with|that have) no label", sample):
            self.assertIn(f"no label {n} (", line)

    def test_the_page_promises_no_deadline(self):
        page = (REPO / "docs" / "offer.md").read_text(encoding="utf-8")
        self.assertNotRegex(page, r"(?i)within \d+ (hour|day|week)")

    def test_four_space_or_tab_indented_fences_follow_commonmark_rules(self):
        # CommonMark 0.31.2 section 4.5: fences may be indented by 0..3 spaces.
        # A 4-space or tab-indented ``` must neither open a fenced block (hiding
        # later headings) nor close an active fenced block early (exposing example
        # headings inside it).
        for prefix in ("    ", "\t"):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace(
                        "REMOVED", f"{prefix}```\n## Price\n"
                    ),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertTrue(ok, (prefix, missing))

            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace(
                        "REMOVED", f"```\n{prefix}```\n## Price\n```\n"
                    ),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, (prefix, missing))
                self.assertTrue(any("Price" in m for m in missing), missing)

    def test_a_readme_mention_only_inside_a_code_block_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text("# README\n\n```\nsee docs/offer.md\n```\n", encoding="utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("README" in m for m in missing), missing)

    def test_an_unusable_path_with_nul_byte_is_reported_cleanly_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            shutil.copy(REPO / "README.md", readme)
            ok, missing = check_offer.check_offer(f"{tmp}/offer\x00.md", readme)
            self.assertFalse(ok)
            self.assertTrue(any("cannot read offer page" in m for m in missing), missing)
            ok, missing = check_offer.check_offer(page, f"{tmp}/README\x00.md")
            self.assertFalse(ok)
            self.assertTrue(any("cannot read README" in m for m in missing), missing)

    def test_nested_list_item_fences_and_indented_code_headings_do_not_satisfy_sections(self):
        # Fenced blocks inside list items (indented relative to the item's content
        # column) must hide example headings and tokens, while closing cleanly when
        # the list item ends.
        for snippet in (
            "1.  Example\n\n    ```\n    ## Price\n    ```\n",
            "- ```\n  ## Price\n  ```\n",
            "Paragraph.\n\n    ## Price\n",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace("REMOVED", snippet),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, snippet)
                self.assertTrue(any("Price" in m for m in missing), missing)

        # An unclosed fence inside a list item ends when the list item ends, so a
        # real top-level heading after the list still counts.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "REMOVED", "1.  Example\n\n    ```\n    example\n\n## Price\n"
                ),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # A required non-heading token inside a list-item fence also stays hidden.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "[order]")
            page.write_text(
                page.read_text(encoding="utf-8") + "\n1.  Example\n\n    ```\n    [order]\n    ```\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("[order]" in m for m in missing), missing)

        # CommonMark §4.1: a thematic break (* * *, - - -) is not a list item, so
        # it must not create a false list context that closes a following fence early.
        for hr in ("* * *", "- - -"):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace(
                        "REMOVED", f"{hr}\n  ```\n## Price\n  ```\n"
                    ),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, hr)
                self.assertTrue(any("Price" in m for m in missing), missing)

        # Headings indented to a list item's content column are valid headings even
        # when absolute indentation exceeds 3 spaces; 4+ spaces past that column are code.
        for valid in ("1.  Example\n\n    ## Price\n", "1. Example\n\n   ## Price\n"):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace("REMOVED", valid),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertTrue(ok, (valid, missing))

        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "REMOVED", "1.  Example\n\n        ## Price\n"
                ),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("Price" in m for m in missing), missing)

        # Tab-indented content inside a list-item fence (e.g. Go code) expands to
        # column 4 (>= fence_base) and must not prematurely close the fence.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "[order]")
            page.write_text(
                page.read_text(encoding="utf-8")
                + '\n1. Example:\n   ```go\n\tfmt.Println("[order]")\n   ```\n',
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("[order]" in m for m in missing), missing)

        # Markers that cannot interrupt a paragraph (ordered != 1, or setext `-`)
        # must not push a list column that would close a following fence early.
        for snippet in (
            "Notes\n2. see below\n   ```\n## Price\n   ```\n",
            "Foo\n-\n  ```\n## Price\n  ```\n",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace("REMOVED", snippet),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, snippet)
                self.assertTrue(any("Price" in m for m in missing), missing)

        # Indented (4-space) code blocks in README or offer page also stay hidden.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text("# README\n\nExample:\n\n    see docs/offer.md\n", encoding="utf-8")
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("README" in m for m in missing), missing)

        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "[order]")
            page.write_text(
                page.read_text(encoding="utf-8") + "\nExample:\n\n    [order]\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("[order]" in m for m in missing), missing)

        # Sibling items in a tight numbered list (1. a / 2. b) keep list scope for
        # fences inside item 2, both hiding example headings and ending cleanly on a
        # top-level heading after the list.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "REMOVED", "1. a\n2. b\n\n    ```\n   ## Price\n    ```\n"
                ),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("Price" in m for m in missing), missing)

        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8") + "\n1. a\n2. b\n   ```\n   x\n## Price\n   ```\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # CommonMark §5.2 (example 280): an empty list item ends at the following
        # blank line, so a following indented-2 fence is top-level and hides ## Price.
        for empty_item in ("-", "1."):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace(
                        "REMOVED", f"{empty_item}\n\n  ```\n## Price\n  ```\n"
                    ),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, empty_item)
                self.assertTrue(any("Price" in m for m in missing), missing)

        # ASCII-only ordered markers: non-ASCII ١. is a paragraph, not a list item,
        # so 4-space ``` is indented code and a following link stays visible.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text(
                "١. Example\n\n    ```\n\n   [Offer](docs/offer.md)\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # Ordered list markers compare start number by value: 01. interrupts a paragraph.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text(
                "Notes\n01. Example\n    ```\n    docs/offer.md\n    ```\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("README" in m for m in missing), missing)

        # Tab stops are preserved relative to the list content column when checking headings.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "REMOVED", "- Example\n\n  \t## Price\n"
                ),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # Consecutive list markers (`- - ``` `) open a fence inside the inner item.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text(
                "- - ```\n    x\n    ```\n    [Offer](docs/offer.md)\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # A list item starting with a thematic break (`- ***`) does not open a paragraph,
        # so an indented line at col 6 is an indented code block.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "[order]")
            page.write_text(
                page.read_text(encoding="utf-8") + "\n- ***\n      [order]\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("[order]" in m for m in missing), missing)

        # A list item starting with an ATX heading (`- ## Price`) counts as a heading.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace("REMOVED", "- ## Price\n"),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # Lazy paragraph continuation keeps the list item open so a following
        # 2-space fence closes with the item before an unindented link.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "offer.md"
            shutil.copy(REPO / "docs" / "offer.md", page)
            readme = Path(tmp) / "README.md"
            readme.write_text(
                "- Example\ncontinued\n  ```\n  x\n[Offer](docs/offer.md)\n",
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertTrue(ok, missing)

        # Outdented different-kind list markers close the prior list item and open
        # a new list item, even when the ordered start number is not 1.
        for snippet in (
            "- a\n2. b\n\n    ```\n   ## Price\n    ```\n",
            "1. a\n2) b\n\n    ```\n   ## Price\n    ```\n",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                page, readme = self._copy_page(tmp, "## Price")
                page.write_text(
                    page.read_text(encoding="utf-8").replace("REMOVED", snippet),
                    encoding="utf-8",
                )
                ok, missing = check_offer.check_offer(page, readme)
                self.assertFalse(ok, snippet)
                self.assertTrue(any("Price" in m for m in missing), missing)

        # Lazy continuation preserves relative indentation so `      ## Price`
        # (4 cols past outer list col 2, inside nested item at col 8) is not a heading.
        with tempfile.TemporaryDirectory() as tmp:
            page, readme = self._copy_page(tmp, "## Price")
            page.write_text(
                page.read_text(encoding="utf-8").replace(
                    "REMOVED", "- a\n   -    b\n      ## Price\n"
                ),
                encoding="utf-8",
            )
            ok, missing = check_offer.check_offer(page, readme)
            self.assertFalse(ok)
            self.assertTrue(any("Price" in m for m in missing), missing)


if __name__ == "__main__":
    unittest.main()
