"""python3 -m advisor diagnose runs/<bundle folder>

Phase 2: with Docker quit, give one saved bundle to the local model and save
its checked answer next to the bundle. Prints a summary, never the evidence.
"""

import argparse
import json
import sys
from pathlib import Path

from advisor import diagnose, server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m advisor")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("diagnose", help="ask the local model about one bundle")
    d.add_argument("bundle", type=Path, help="a runs/<time>-<alert> folder")
    args = parser.parse_args(argv)
    try:
        path = diagnose.run(args.bundle)
    except (diagnose.Refused, server.Refused) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    record = json.loads(path.read_text())
    timings = record.get("timings") or {}
    print(f"Answer: {path}")
    print(f"  {record['seconds']} s; prompt {timings.get('prompt_n')} tokens, "
          f"answer {timings.get('predicted_n')} tokens")  # fmt: skip
    print(f"  valid: {record['valid']}")
    for p in record["problems"]:
        print(f"  problem: {p}")
    for d in record["dropped"]:
        print(f"  quote {d['item']} dropped: {d['why']}")
    return 0 if record["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
