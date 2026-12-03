"""Run from the repository root with python -m tools.run_tests."""
import argparse
import sys
import unittest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-skips", action="store_true", help="fail if any tests are skipped")
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"Tests run: {result.testsRun}, skipped: {len(result.skipped)}", file=sys.stderr)
    return int(not result.wasSuccessful() or (args.no_skips and bool(result.skipped)))


if __name__ == "__main__":
    sys.exit(main())
