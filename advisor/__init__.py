"""The assistant's side: a saved evidence bundle in, one checked answer out.

No cluster access at all: nothing here imports the collector (oncall), which
is the only code that holds a cluster credential.
"""
