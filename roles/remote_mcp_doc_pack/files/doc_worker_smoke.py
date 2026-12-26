#!/usr/bin/env python3
"""Socket smoke for the document worker (U2.1b).

hello/health/capabilities, pre-cancel, fail-closed bogus
source, and a secret sentinel that must not echo in any response.
Prints one JSON summary line; exit 1 on any failed assertion.
"""
import argparse
import json
import socket
import struct
import time
import uuid

SENTINEL = "SMOKE-SENTINEL-" + uuid.uuid4().hex


def rpc(sock_path, frame, read_terminal=True):
    payload = json.dumps(frame).encode()
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(20)
    conn.connect(sock_path)
    conn.sendall(struct.pack(">I", len(payload)) + payload)
    frames = []
    if read_terminal:
        buf = b""
        while True:
            while len(buf) < 4:
                chunk = conn.recv(65536)
                if not chunk:
                    raise RuntimeError("eof waiting for frame header")
                buf += chunk
            (length,) = struct.unpack(">I", buf[:4])
            while len(buf) < 4 + length:
                chunk = conn.recv(65536)
                if not chunk:
                    raise RuntimeError("eof waiting for frame body")
                buf += chunk
            frames.append(json.loads(buf[4:4 + length]))
            buf = buf[4 + length:]
            if frames[-1]["type"] in ("response", "hello_ack", "health_ack"):
                break
    conn.close()
    return frames


def request(rid, deadline_ms=10000, secrets=None):
    frame = {
        "proto": 1, "type": "request", "request_id": rid,
        "tool": "document_inspect", "slot": "light",
        "args": {"source": "sha256:" + "a" * 64},
        "deadline_ms": deadline_ms,
    }
    if secrets:
        frame["args"]["password_ref"] = "pw_smoke"
        frame["secrets"] = {"pw_smoke": secrets["password"]}
    return frame


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--expect-digest", default="")
    ap.add_argument("--expect-profile", default="vm-doc")
    args = ap.parse_args()
    checks = {}

    hello = rpc(args.socket, {"proto": 1, "type": "hello"})[0]
    checks["hello_type"] = hello["type"] == "hello_ack"
    checks["profile"] = hello["deployment_profile"] == args.expect_profile
    if args.expect_digest:
        checks["image_digest"] = hello.get("image_digest") == args.expect_digest
    checks["models_verified"] = bool(hello["models"]) and all(
        m["verified"] for m in hello["models"])
    engines = {e["name"]: e["available"] for e in hello["engines"]}
    checks["engines"] = engines
    checks["ghostscript_absent"] = engines.get("ghostscript") is False

    health = rpc(args.socket, {"proto": 1, "type": "health"})[0]
    checks["health_ok"] = health["type"] == "health_ack" and health["ok"] is True

    rid = "smoke-cancel-" + uuid.uuid4().hex[:12]
    rpc(args.socket, {"proto": 1, "type": "cancel", "request_id": rid},
        read_terminal=False)
    time.sleep(0.3)  # cancel is fire-and-forget on its own conn
    resp = rpc(args.socket, request(rid))[-1]
    checks["pre_cancel"] = (
        resp["ok"] is False and resp["error"]["error_code"] == "cancelled")

    rid = "smoke-secret-" + uuid.uuid4().hex[:12]
    frames = rpc(args.socket, request(rid, secrets={"password": SENTINEL}))
    checks["sentinel_absent"] = SENTINEL not in json.dumps(frames)
    resp = frames[-1]
    # document_inspect is implemented since U2.2; a bogus artifact
    # id must fail closed (any typed error) without echoing the
    # sentinel. Pre-U2.2 images reported missing_dependency.
    checks["bogus_source_fail_closed"] = (
        resp["ok"] is False
        and resp["error"]["error_code"] in (
            "missing_dependency", "timeout", "validation_failed",
            "unsupported_format", "worker_unavailable"))

    rid = "smoke-deadline-" + uuid.uuid4().hex[:12]
    resp = rpc(args.socket, request(rid, deadline_ms=100))[-1]
    checks["deadline_fail_closed"] = resp["ok"] is False
    checks["deadline_error"] = resp["error"]["error_code"]

    checks["models"] = [m["name"] for m in hello["models"]]
    checks["warnings"] = hello.get("warnings", [])
    ok = all(v is True for v in checks.values() if isinstance(v, bool))
    print(json.dumps({"ok": ok, "checks": checks}, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
