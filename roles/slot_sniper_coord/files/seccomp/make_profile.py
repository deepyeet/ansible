#!/usr/bin/env python3
"""Derive the slot-sniper coordinator seccomp profile from Docker's
default profile by additionally allowing adjtimex(2).

Why: internal/store/clock_sync_linux.go calls unix.Adjtimex with
modes=0 (read-only clock-state query) and fails closed
(ErrClockUnsynced, all lease claims refused) on any error. Docker's
default seccomp profile allows adjtimex only when CAP_SYS_TIME is
present; granting that cap would let the container step the host
clock, which is exactly what must not happen. Allowing the syscall
itself is safe here: without CAP_SYS_TIME the kernel rejects any
adjtimex call that tries to modify the clock (modes != 0), so the
container can read clock state but never set it.

Usage: make_profile.py <docker-default.json> <output.json>

The base profile must match the Pi's Docker engine version (the
default profile is versioned with the engine; moby/profiles
seccomp/default.json at the matching tag). The role asserts the
base file exists and runs this script on the Pi at deploy time, so
the generated profile never drifts from the engine it runs under
by more than the owner's fetch.
"""
import json
import os
import sys
import tempfile


def derive(base):
    if base.get("defaultAction") != "SCMP_ACT_ERRNO":
        raise SystemExit(
            "base profile defaultAction is %r, want SCMP_ACT_ERRNO; "
            "refusing to derive from a non-default profile"
            % base.get("defaultAction")
        )
    rules = base.setdefault("syscalls", [])
    # Remove adjtimex from any existing rule (the cap-gated
    # CAP_SYS_TIME rule) so exactly one rule governs it.
    for rule in rules:
        names = rule.get("names")
        if names and "adjtimex" in names:
            rule["names"] = [n for n in names if n != "adjtimex"]
    rules[:] = [r for r in rules if r.get("names")]
    rules.append({"names": ["adjtimex"], "action": "SCMP_ACT_ALLOW"})
    return base


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    src, dst = argv[1], argv[2]
    with open(src, "r", encoding="utf-8") as f:
        profile = derive(json.load(f))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(profile, f, indent=1)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    except BaseException:
        os.unlink(tmp)
        raise
    print("wrote %s (default profile + adjtimex allow)" % dst)


if __name__ == "__main__":
    main(sys.argv)
