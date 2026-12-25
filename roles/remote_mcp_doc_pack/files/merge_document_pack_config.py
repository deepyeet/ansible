#!/usr/bin/env python3
"""Merge a document_pack block into an existing remote-mcp config.

Preserves every other key (including token_sha256, which is never
printed). Writes atomically at 0600 only when the block actually
changes; keeps a one-time .prev-docpack backup of the pre-merge
config for rollback. Prints changed|unchanged.
"""
import argparse
import json
import os
import pathlib
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--block-json", required=True)
    args = ap.parse_args()
    path = pathlib.Path(args.config)
    block = json.loads(args.block_json)
    if path.is_symlink() or not path.is_file():
        print("config missing or symlink; refusing", file=sys.stderr)
        return 1
    raw = path.read_bytes()
    cfg = json.loads(raw)
    if cfg.get("document_pack") == block:
        print("unchanged")
        return 0
    backup = path.with_name(path.name + ".prev-docpack")
    if not backup.exists():
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
    cfg["document_pack"] = block
    tmp = path.with_name(path.name + ".tmp-docpack")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    print("changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
