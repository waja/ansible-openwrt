"""Store a base64-encoded backup from stdin and print its SHA-256 sum."""

import base64
import hashlib
import os
import sys

path = sys.argv[1]
data = base64.b64decode(sys.stdin.read())

os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
# Backups contain password hashes and private keys.
descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "wb") as backup:
    backup.write(data)

with open(path, "rb") as backup:
    print(hashlib.sha256(backup.read()).hexdigest())
