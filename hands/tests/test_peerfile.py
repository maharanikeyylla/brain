"""teeny_hands.peerfile: a peers file line that is not UTF-8 is skipped like
any other line that is not a name, instead of crashing the read."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))

from teeny_hands import hand, peerfile  # noqa: E402


def parse(text):
    if not text.isalpha():
        raise hand.HandError(f"not a name: {text!r}")
    return text


class Peerfile(unittest.TestCase):
    def test_an_undecodable_line_is_skipped_and_good_names_still_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "brain").mkdir()
            (root / "brain" / "peers.txt").write_bytes(b"alice\n\xff\xfe\nbob\n")
            with mock.patch.dict(os.environ, {"TEENY_ROOT": str(root)}):
                kept, skipped = peerfile.names("brain/peers.txt", parse)
            self.assertEqual(kept, ["alice", "bob"])
            self.assertEqual(len(skipped), 1)

    def test_a_bom_is_not_part_of_the_first_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "brain").mkdir()
            (root / "brain" / "peers.txt").write_bytes(b"\xef\xbb\xbfalice\nbob\n")
            with mock.patch.dict(os.environ, {"TEENY_ROOT": str(root)}):
                kept, skipped = peerfile.names("brain/peers.txt", parse)
            self.assertEqual(kept, ["alice", "bob"])
            self.assertEqual(skipped, [])


if __name__ == "__main__":
    unittest.main()
