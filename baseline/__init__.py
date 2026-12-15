"""A rules-only baseline: the runbooks' first steps as code, no model.

The question every AI evaluation must answer: does the AI do better than a
short script that follows the runbooks? Each rule in baseline/rules.py comes
from the playground's docs/runbooks.md, quoted next to it, not from the
scenarios or their answer keys.

Written on 15 Dec 2026, after the AI's answers had been read and scored (the
results say so). Frozen, committed and tagged before its first run on the 20
evaluation bundles, and run once.

Its answer has the AI's exact shape and goes through the AI's checker
(advisor/answer.py), so it is scored against the same keys.
"""
