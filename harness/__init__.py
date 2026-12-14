"""The test harness: breaks and restores the playground for each scenario.

It runs with the admin kubeconfig and the author's git login, so it lives
apart from the assistant, which only ever gets a read-only identity
(docs/decisions.md, decision 6).
"""
