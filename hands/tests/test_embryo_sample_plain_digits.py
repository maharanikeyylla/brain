import argparse, importlib.util, sys, unittest
from pathlib import Path

EMBRYO = Path(__file__).resolve().parents[2] / "brain" / "skills" / "own-model" / "embryo"
sys.path.insert(0, str(EMBRYO))
spec = importlib.util.spec_from_file_location("embryo_sample_plain_digits", EMBRYO / "sample.py")
sample = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sample)

class EmbryoSamplePlainDigitsTest(unittest.TestCase):
    def test_a_numeric_argument_is_plain_digits_only(self):
        parse = sample._bounded(1, 100, "-n")
        self.assertEqual(parse("5"), 5)
        self.assertEqual(parse("0005"), 5)
        for bad in ("1_0", "+5", " 5", "5 ", "\u0665", "9" * 5000, "0", "101", "-1", ""):
            with self.assertRaises(argparse.ArgumentTypeError, msg=bad[:20]):
                parse(bad)

if __name__ == "__main__":
    unittest.main()
