"""python3 -m bot import-key PATH [--replace] | fingerprint

import-key   moves GitHub's downloaded .pem into the Keychain and deletes it
fingerprint  shows the stored key's fingerprint (never the key)
"""

import argparse
import sys
from pathlib import Path

from bot import key, keychain
from bot.keychain import Run, _run


def main(argv: list[str] | None = None, run: Run = _run) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m bot")
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser(
        "import-key", help="move the App's .pem into the Keychain"
    )
    imp.add_argument("path", type=Path)
    imp.add_argument("--replace", action="store_true", help="replace a stored key")
    commands.add_parser("fingerprint", help="the stored key's fingerprint")
    args = parser.parse_args(argv)

    try:
        if args.command == "import-key":
            printed = key.import_key(
                args.path.expanduser(), replace=args.replace, run=run
            )
            print(f"Stored in the Keychain as {keychain.SERVICE}/{keychain.ACCOUNT}.")
            print("Read back and compared with the file: identical.")
            print(f"Deleted {args.path}.")
        else:
            printed = key.stored_fingerprint(run=run)
    except (key.KeyFileError, keychain.KeychainError) as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 1
    print(f"Fingerprint: {printed}")
    print('Compare it with the one under "Private keys" on the App\'s page.')
    return 0


if __name__ == "__main__":
    sys.exit(main())
