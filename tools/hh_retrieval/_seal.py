import sys
from hh_retrieval.phase15_secret import seal_session_secret

raw = sys.stdin.read()
seal_session_secret(raw, replace=True)
print("SEALED_OK")
