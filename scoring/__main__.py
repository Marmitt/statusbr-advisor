"""python3 -m scoring sheets: write the scoring sheets into runs/scoring/."""

import argparse
import sys
from pathlib import Path

from scoring import sheet

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m scoring")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sheets", help="one sheet per scenario, run numbers hidden")
    parser.parse_args(argv)
    letters = sheet.write_all(ROOT, ROOT / "runs" / "scoring")
    count = sum(len(v) for v in letters.values())
    print(f"{len(letters)} sheets, {count} answers, in runs/scoring/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
