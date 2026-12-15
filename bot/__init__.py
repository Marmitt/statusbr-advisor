"""The bot: turns a checked answer into a draft pull request on statusbr-k8s.

It acts as a GitHub App (docs/decisions.md, decision 10), never as a person.
Its private key lives in the macOS Keychain (bot/keychain.py) and is read
only into memory, to sign a 10-minute login that is traded for a 1-hour
token.
"""
