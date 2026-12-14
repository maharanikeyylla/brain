#!/usr/bin/env python3
"""check-offer: check the offer page has every required section and link.

Reads docs/offer.md and README.md (from the checkout this tool ships in)
and reports what is missing:

    python3 run.py [--page <path>] [--readme <path>]

Exit 0 when the page is complete, 1 when anything is missing. Prints one
JSON object: {"ok": true|false, "missing": [...]}.
"""
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DEFAULT_PAGE = REPO / "docs" / "offer.md"
DEFAULT_README = REPO / "README.md"

REQUIRED_SECTIONS = (
    "Taking requests, not payment",
    "## What it is",
    "## What's included",
    "## What's not included",
    "## Price",
    "## Delivery",
    "## Sample report",
    "## How to order",
    "[order]",
)


_LIST_MARKER = re.compile(r"([-+*]|[0-9]{1,9}[.)])([ \t]+|$)")
_THEMATIC_BREAK = re.compile(r"^(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_SETEXT_UNDERLINE = re.compile(r"^(?:=+|-+)[ \t]*$")
_ATX_HEADING = re.compile(r"^#{1,6}(?:[ \t]|$)")


def _indent(line):
    """Return (column, index) of the first non-space/tab char (CommonMark 4-column tab stops)."""
    col = 0
    for idx, ch in enumerate(line):
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            return col, idx
    return col, len(line)


def _expanded_width(start_col, text):
    col = start_col
    for ch in text:
        col += (4 - (col % 4)) if ch == "\t" else 1
    return col - start_col


def _opening_fence(text):
    if text and text[0] in "`~":
        run = len(text) - len(text.lstrip(text[0]))
        if run >= 3 and not (text[0] == "`" and "`" in text[run:]):
            return text[0], run
    return None


def _list_marker_can_start(text, in_paragraph, popped):
    match = _LIST_MARKER.match(text)
    if not match:
        return None
    marker, sep = match.group(1), match.group(2)
    marker_kind = marker[-1]
    rest = text[match.end():]
    can_start = (
        popped
        or not in_paragraph
        or (
            bool(rest.strip())
            and (marker_kind not in ".)" or int(marker[:-1]) == 1)
        )
    )
    return (marker, sep, rest) if can_start else None


def _visible_lines(page):
    """Lines outside fenced and indented code blocks: a line inside a code
    block is an example, not a section of the page.

    Rules follow CommonMark 0.31.2 sections 2.2, 4.1, 4.4, 4.5, and 5.2:
    indentation is measured with 4-column tab stops relative to the enclosing
    container (top-level or active list item's content column). Opening and
    closing fences may be indented by 0 to 3 columns past that column; four or
    more columns outside a paragraph is an indented code block and is skipped.
    A backtick fence's info string must not contain a backtick, so an inline
    span like ```example``` never opens a block. A fenced block closes on a
    matching fence at least as long as the opening run (with only optional
    trailing spaces or tabs), or when an enclosing list item ends.
    """
    lines = []
    list_stack = []  # [content_col, is_empty]
    fence_char = None
    fence_len = 0
    fence_base = 0
    in_paragraph = False
    for line in page.splitlines():
        blank = not line.strip()
        lead, first_idx = _indent(line)
        if fence_char is not None:
            if not blank and fence_base > 0 and lead < fence_base:
                # Enclosing list item ended; close its nested fence and process this line.
                fence_char = None
                fence_len = 0
                fence_base = 0
            else:
                if not blank and fence_base <= lead <= fence_base + 3:
                    closing = line[first_idx:].rstrip(" \t")
                    if closing and set(closing) == {fence_char} and len(closing) >= fence_len:
                        fence_char = None
                        fence_len = 0
                        fence_base = 0
                continue
        if blank:
            in_paragraph = False
            # CommonMark §5.2: an empty list item ends at a following blank line.
            while list_stack and list_stack[-1][1]:
                list_stack.pop()
            lines.append(line)
            continue
        keep = len(list_stack)
        while keep > 0 and lead < list_stack[keep - 1][0]:
            keep -= 1
        popped = keep < len(list_stack)
        new_base = list_stack[keep - 1][0] if keep > 0 else 0
        after = line[first_idx:]
        if popped:
            if in_paragraph:
                # CommonMark §5.2: an outdented line that cannot interrupt the
                # open paragraph is a lazy continuation and keeps the list open.
                interrupts = lead < new_base + 4 and (
                    _opening_fence(after) is not None
                    or _THEMATIC_BREAK.match(after) is not None
                    or _ATX_HEADING.match(after) is not None
                    or _list_marker_can_start(after, True, True) is not None
                )
                if not interrupts:
                    lines.append((" " * (lead - new_base)) + after)
                    continue
            del list_stack[keep:]
        if list_stack:
            list_stack[-1][1] = False
        base = list_stack[-1][0] if list_stack else 0
        if lead >= base + 4:
            if not in_paragraph:
                # CommonMark §4.4 indented code block.
                continue
            lines.append((" " * (lead - base)) + after)
            continue
        opened = _opening_fence(after)
        if opened is not None:
            fence_char, fence_len = opened
            fence_base = base
            in_paragraph = False
            continue
        if _THEMATIC_BREAK.match(after) or (
            in_paragraph and not popped and _SETEXT_UNDERLINE.match(after)
        ):
            in_paragraph = False
            lines.append((" " * (lead - base)) + after)
            continue
        if _ATX_HEADING.match(after):
            in_paragraph = False
            lines.append((" " * (lead - base)) + after)
            continue
        first_marker = _list_marker_can_start(after, in_paragraph, popped)
        if first_marker is not None:
            cur_col = lead
            cur_marker = first_marker
            while True:
                marker, sep, rest = cur_marker
                sep_width = _expanded_width(cur_col + len(marker), sep)
                is_empty = not rest.strip()
                col = cur_col + len(marker) + (
                    1 if (is_empty or sep_width > 4) else sep_width
                )
                list_stack.append([col, is_empty])
                if is_empty:
                    in_paragraph = False
                    lines.append("")
                    break
                if sep_width > 4:
                    in_paragraph = False
                    break
                cur_col = col
                opened = _opening_fence(rest)
                if opened is not None:
                    fence_char, fence_len = opened
                    fence_base = col
                    in_paragraph = False
                    break
                if _THEMATIC_BREAK.match(rest) or _ATX_HEADING.match(rest):
                    in_paragraph = False
                    lines.append(rest)
                    break
                nested = _list_marker_can_start(rest, False, False)
                if nested is not None:
                    list_stack[-1][1] = False
                    cur_marker = nested
                    continue
                in_paragraph = True
                lines.append(rest)
                break
            continue
        in_paragraph = True
        lines.append((" " * (lead - base)) + after)
    return lines


def check_offer(page_path, readme_path):
    """Return (ok, missing): the list of required sections/links not found."""
    missing = []
    try:
        page = Path(page_path).read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        return False, [f"cannot read offer page {page_path}: {e}"]
    lines = _visible_lines(page)
    headings = {
        line.strip()
        for line in lines
        if _indent(line)[0] <= 3
    }
    text = "\n".join(lines)
    for section in REQUIRED_SECTIONS:
        # A required heading must be a heading: as a substring, "## Price"
        # also matches "### Price" and "## Prices and fees". A heading (or
        # line) inside a fenced code block is an example, not a section.
        present = section in headings if section.startswith("## ") else section in text
        if not present:
            missing.append(f"offer page is missing {section!r}")
    try:
        readme = Path(readme_path).read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        return False, missing + [f"cannot read README {readme_path}: {e}"]
    if "docs/offer.md" not in "\n".join(_visible_lines(readme)):
        missing.append("README does not link to docs/offer.md")
    return not missing, missing


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    page = str(DEFAULT_PAGE)
    readme = str(DEFAULT_README)
    seen = set()
    i = 0
    while i < len(argv):
        if argv[i] in ("--page", "--readme") and i + 1 < len(argv):
            if argv[i] in seen:
                # A flag named twice has no one value: keeping the last
                # silently discards the first, so a call that named two
                # pages (or two READMEs) would check one of them and say
                # nothing. Refuse it, like an unknown argument.
                print(f"check-offer: {argv[i]} given twice", file=sys.stderr)
                return 1
            seen.add(argv[i])
            if argv[i] == "--page":
                page = argv[i + 1]
            else:
                readme = argv[i + 1]
            i += 2
        else:
            print(f"check-offer: unknown argument {argv[i]!r}", file=sys.stderr)
            return 1
    ok, missing = check_offer(page, readme)
    print(json.dumps({"ok": ok, "missing": missing}, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
