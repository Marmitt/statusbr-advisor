"""python3 -m scoring sheets|baseline: write the scoring sheets into runs/scoring/."""

import argparse
import sys
from pathlib import Path

from scoring import sheet

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m scoring")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sheets", help="one sheet per scenario, run numbers hidden")
    sub.add_parser("baseline", help="the keys and the frozen baseline's answers")
    args = parser.parse_args(argv)
    if args.command == "baseline":
        count = sheet.write_baseline(ROOT, ROOT / "runs" / "scoring")
        print(f"{count} baseline answers, in runs/scoring/baseline.md")
        return 0
    letters = sheet.write_all(ROOT, ROOT / "runs" / "scoring")
    count = sum(len(v) for v in letters.values())
    print(f"{len(letters)} sheets, {count} answers, in runs/scoring/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
