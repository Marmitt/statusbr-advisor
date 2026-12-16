"""python3 -m bot import-key PATH [--replace] | fingerprint | set-app-id N | check

import-key   moves GitHub's downloaded .pem into the Keychain and deletes it
fingerprint  shows the stored key's fingerprint (never the key)
set-app-id   saves the App ID (not a secret) outside the repo
check        logs in as the App and shows what it can reach, then revokes
propose      checks an answer and shows the pull request it would open;
             with --open, pushes an oncall/ branch and opens it as a draft
replay       runs the fix checker on the recorded answers in eval/ (offline)
prove        tries, as the bot, every action the rules must refuse (step 5)
"""

import argparse
import sys
from pathlib import Path

from bot import check, github, key, keychain, propose, prove, replay
from bot.keychain import Run, _run
from common.clean import visible


def main(argv: list[str] | None = None, run: Run = _run) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m bot")
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser(
        "import-key", help="move the App's .pem into the Keychain"
    )
    imp.add_argument("path", type=Path)
    imp.add_argument("--replace", action="store_true", help="replace a stored key")
    commands.add_parser("fingerprint", help="the stored key's fingerprint")
    app = commands.add_parser("set-app-id", help="save the App ID (not a secret)")
    app.add_argument("app_id")
    commands.add_parser("check", help="what the bot can reach (read-only)")
    prop = commands.add_parser("propose", help="the pull request for one answer")
    prop.add_argument("record", type=Path)
    prop.add_argument("--open", action="store_true",
                      help="really push the branch and open the draft")  # fmt: skip
    commands.add_parser("replay", help="the fix checker on eval/'s answers")
    commands.add_parser("prove", help="try the blocked actions for real")
    args = parser.parse_args(argv)

    try:
        if args.command == "import-key":
            printed = key.import_key(
                args.path.expanduser(), replace=args.replace, run=run
            )
            print(f"Stored in the Keychain as {keychain.SERVICE}/{keychain.ACCOUNT}.")
            print("Read back and compared with the file: identical.")
            print(f"Deleted {args.path}.")
        elif args.command == "fingerprint":
            printed = key.stored_fingerprint(run=run)
        elif args.command == "set-app-id":
            github.save_app_id(args.app_id)
            print(f"Saved App ID {args.app_id} in {github.SETTINGS}.")
            return 0
        elif args.command == "propose":
            return _propose(args.record, args.open)
        elif args.command == "replay":
            return _replay()
        elif args.command == "prove":
            results = prove.prove(*github.credentials())
            for ok, text in results:
                print(f"{'ok     ' if ok else 'PROBLEM'}  {visible(text)}")
            print(f"Saved: {prove.save(results, ROOT / 'runs')}")
            return 0 if all(ok for ok, _ in results) else 1
        else:
            results = check.check(*github.credentials())
            for ok, text in results:
                print(f"{'ok     ' if ok else 'PROBLEM'}  {visible(text)}")
            return 0 if all(ok for ok, _ in results) else 1
    except (
        key.KeyFileError,
        keychain.KeychainError,
        github.GitHubError,
        propose.ProposeError,
    ) as e:
        print(f"Refused: {visible(e)}", file=sys.stderr)
        return 1
    print(f"Fingerprint: {printed}")
    print('Compare it with the one under "Private keys" on the App\'s page.')
    return 0


ROOT = Path(__file__).resolve().parent.parent


def _propose(record: Path, open_pr: bool) -> int:
    result = propose.propose(record, ROOT / "runs", open_pr=open_pr)
    print(f"Outcome: {result['outcome']} ({result['kind']})")
    for refusal in result["refusals"]:
        print(f"  refused: {visible(refusal)}")
    for warning in result["warnings"]:
        print(f"  warning: {visible(warning)}")
    if result["outcome"] != "pull_request":
        return 0
    print(f"Branch: {result['branch']}\nTitle: {visible(result['title'])}\n")
    print(result["body"])  # made visible and redacted in bot/pr.py
    print("\n--- the commit ---\n" + visible(result["diff"]))
    if result["opened"]:
        print(f"Opened draft #{result['number']}: {result['url']}")
    else:
        print("Dry run: nothing pushed. Add --open to push and open the draft.")
    return 0


def _replay() -> int:
    rows = replay.replay(ROOT / "eval", ROOT / "runs",
                         ROOT / "work" / "statusbr-k8s",
                         ROOT / "runs" / "checker" / "replay.json")  # fmt: skip
    for row in rows:
        print(f"{row['who']:8} {row['scenario']}{row['letter']:1} "
              f"{row['score']:9} {row['outcome']}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
