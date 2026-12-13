"""Redacted credential scan. Never prints matching source or credential values.

Default scans the tracked working tree (CI gate). --history scans all reachable
Git objects and exits nonzero if legacy exposures exist. Heuristics are not proof
of revocation; rotate credentials at the issuer before rewriting history.
"""

import argparse
import re
import subprocess
from io import BytesIO
from pathlib import Path

PATTERNS = [
    rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+",
    rb"(?:sk-|ghp_|gho_|github_pat_)[A-Za-z0-9_-]{20,}",
    rb"[0-9]{8,12}:AA[A-Za-z0-9_-]{30,}",
    rb"(?i)(?:exa_api_key|supabase_key|supabase_service_role_key|email_password)"
    rb"\s*=\s*['\"][^'\"\r\n]{16,}['\"]",
]


def suspicious(data: bytes) -> bool:
    return any(re.search(pattern, data) for pattern in PATTERNS)


def scan(history: bool) -> int:
    hits = 0
    if history:
        objects = subprocess.check_output(["git", "rev-list", "--objects", "--all"]).splitlines()
        names = b"\n".join(obj.split(b" ", 1)[0] for obj in objects) + b"\n"
        metadata = subprocess.check_output(["git", "cat-file", "--batch-check"], input=names)
        blobs = (
            b"\n".join(
                line.split()[0] for line in metadata.splitlines() if line.split()[1] == b"blob"
            )
            + b"\n"
        )
        stream = BytesIO(subprocess.check_output(["git", "cat-file", "--batch"], input=blobs))
        while header := stream.readline():
            sha, _kind, size = header.split()
            data = stream.read(int(size))
            stream.read(1)  # batch protocol newline after the exact blob length
            if suspicious(data):
                hits += 1
                blob_id = sha.decode()[:12]
                print(f"Credential-like content in historical blob {blob_id} (redacted)")
    else:
        paths = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
        for name in filter(None, paths):
            path = Path(name)
            if path.is_file() and suspicious(path.read_bytes()):
                hits += 1
                print(f"Credential-like content in {name} (redacted)")
    print(f"{'History' if history else 'Tracked tree'}: {hits} flagged blobs/files")
    return int(hits > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true")
    raise SystemExit(scan(parser.parse_args().history))
