"""python3 -m baseline answer runs/<bundle folder> [...]

Run the runbook rules on saved bundles (no model, no cluster) and save each
checked answer next to its bundle. Prints a summary, never the evidence.
"""

import argparse
import json
import sys
from pathlib import Path

from baseline import run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m baseline")
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("answer", help="run the rules on one or more bundles")
    a.add_argument("bundles", type=Path, nargs="+", help="runs/<time>-<alert> folders")
    args = parser.parse_args(argv)
    status = 0
    for bundle in args.bundles:
        try:
            path = run.run(bundle)
        except run.Refused as e:
            print(f"REFUSED {bundle.name}: {e}", file=sys.stderr)
            status = 2
            continue
        record = json.loads(path.read_text())
        fix = record["answer"]["fix"]
        print(f"{bundle.name}: rule {record['rule']}, fix {fix['kind']}, "
              f"valid {record['valid']}, {len(record['dropped'])} dropped")  # fmt: skip
        if not record["valid"]:
            status = max(status, 1)
    return status


if __name__ == "__main__":
    sys.exit(main())
