#!/usr/bin/env python3
"""Opt-in loopback synthetic stress; no workload runs without both safety flags.

Default phases: 600s idle, 10s WS ramp, 900s 200 WS, 900s mixed (20 RAG / 5 metrics /
25MiB synthetic PDF), 300s cooldown. No accounts or infrastructure are created.
All supplied student usernames must have the explicit synthetic prefix and mock
LLM settings. Missing coverage is reported as pending, never passed.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import threading
import time
from uuid import uuid4
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ws_probe import (Closed, ProbeError, WebSocket, compensate, http_base, http_request,
                      local_url, probe, room_url, safe_code, synchronize, write_json)


class Evidence:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.rows = []
        self.active = set()
        self.peak_active = 0
        self.acks = set()
        self.broadcast_observations = 0
        self.sockets = {}
        self.observations = set()
        self.fault_case = None
        self.fault_deadline = 0
        self.pongs = {}
        self.rag_success = {}
        self.stream = (self.directory / "requests.raw.tsv").open("w", encoding="utf-8", newline="")
        self.writer = csv.writer(self.stream, delimiter="\t")
        self.writer.writerow(["utc", "phase", "kind", "worker", "status", "latency_ms", "count", "code"])

    def record(self, phase, kind, worker, status, latency_ms=0, count=0, code=""):
        row = [datetime.now(timezone.utc).isoformat(), phase, kind, worker, status, round(latency_ms, 3), count, code]
        with self.lock:
            if self.stream.closed:
                return
            self.rows.append(row)
            self.writer.writerow(row)
            self.stream.flush()

    def close(self):
        self.stream.close()

    def begin_redis_fault(self, seconds):
        with self.lock:
            self.fault_case = "redis"
            self.fault_deadline = time.monotonic() + max(0, seconds)

    def end_fault(self):
        with self.lock:
            self.fault_case = None
            self.fault_deadline = 0

    def redis_fault_active(self):
        with self.lock:
            return self.fault_case == "redis" and time.monotonic() < self.fault_deadline

    def failure(self, phase, kind, worker, *, error=None, status=None, latency_ms=0):
        """Only explicit Redis-window network/503 failures are expected faults."""
        allowed = status == 503 or transient_redis_error(error)
        expected = self.redis_fault_active() and kind in {"connection", "readiness", "rag", "rag_conversation"} and allowed
        code = f"HTTP_{status}" if status is not None else error.code if isinstance(error, ProbeError) else type(error).__name__
        self.record(phase, kind, worker, "fault_observed" if expected else "failed", latency_ms, code=code)
        return expected

    def progress(self, kind, worker):
        with self.lock:
            (self.pongs if kind == "pong" else self.rag_success)[worker] = time.monotonic()

    def recovered_clients(self, since, ws_clients, rag_clients):
        with self.lock:
            return (len(self.active) == ws_clients
                    and all(index in self.pongs and self.pongs[index] >= since for index in range(ws_clients))
                    and all(index in self.rag_success and self.rag_success[index] >= since for index in range(rag_clients)))

    def connection(self, worker, active, ws=None):
        with self.lock:
            if active:
                self.active.add(worker)
                self.sockets[worker] = ws
            else:
                self.active.discard(worker)
                self.sockets.pop(worker, None)
            self.peak_active = max(self.peak_active, len(self.active))

    def acknowledged(self, worker, seq):
        with self.lock:
            self.acks.add((worker, seq))
            self.broadcast_observations = sum(any(source != viewer and number == observed for source, number in self.acks)
                                              for viewer, observed in self.observations)

    def observed(self, worker, seq):
        with self.lock:
            self.observations.add((worker, seq))
            if any(source != worker and number == seq for source, number in self.acks):
                self.broadcast_observations += 1

    def interrupt_sockets(self):
        with self.lock:
            sockets = list(self.sockets.values())
        for ws in sockets:
            try:
                ws.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def transient_redis_error(error):
    if isinstance(error, Closed):
        return error.close_code in {1001, 1006, 1011, 1012, 1013}
    if isinstance(error, ProbeError):
        return error.code in {"ROOM_DISCOVERY_HTTP_503", "EVENTS_HTTP_OR_SCHEMA_503", "WS_HANDSHAKE_EOF"}
    if isinstance(error, URLError):
        return transient_redis_error(error.reason)
    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    return isinstance(error, OSError) and error.errno in {errno.ECONNRESET, errno.ECONNREFUSED,
        errno.ECONNABORTED, errno.ETIMEDOUT, errno.EPIPE, errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH}


def bash_executable(explicit=None):
    if explicit:
        candidate = shutil.which(explicit) or (explicit if Path(explicit).is_file() else None)
        if not candidate:
            raise ProbeError("BASH_EXECUTABLE_REQUIRED")
        return str(Path(candidate).resolve())
    if os.name == "nt":
        candidates = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe",
                      Path(os.environ.get("LOCALAPPDATA", "C:/Users/Default/AppData/Local")) / "Programs/Git/bin/bash.exe"]
        found = shutil.which("bash")
        if found and "/windows/system32/" not in Path(found).as_posix().lower():
            candidates.append(Path(found))
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate.resolve())
        raise ProbeError("GIT_BASH_REQUIRED_SET_BASH_BIN")
    found = shutil.which("bash")
    if not found:
        raise ProbeError("BASH_EXECUTABLE_REQUIRED")
    return found


def tokens_from_env(name):
    raw = os.environ.get(name, "").strip()
    if not raw:
        raise ProbeError("STUDENT_TOKEN_POOL_MISSING")
    try:
        tokens = json.loads(raw) if raw.startswith("[") else [item.strip() for item in raw.split(",")]
    except ValueError:
        raise ProbeError("INVALID_TOKEN_POOL") from None
    if not isinstance(tokens, list) or not tokens or any(not isinstance(value, str) or not value.strip() for value in tokens):
        raise ProbeError("INVALID_TOKEN_POOL")
    return list(dict.fromkeys(value.strip() for value in tokens))


def require_synthetic(base, tokens, prefix, timeout):
    status, config, _ = http_request(base, "/api/v1/auth/config", timeout=timeout)
    if status != 200 or not isinstance(config, dict) or config.get("model_provider") != "mock":
        raise ProbeError("SERVER_MOCK_PROVIDER_REQUIRED")
    identities = set()
    for token in tokens:
        status, data, _ = http_request(base, "/api/v1/auth/me", token, timeout=timeout)
        if status != 200 or not isinstance(data, dict):
            raise ProbeError("SYNTHETIC_SESSION_INVALID")
        user = data.get("user", {})
        if user.get("role") != "student" or not str(user.get("username", "")).startswith(prefix):
            raise ProbeError("SYNTHETIC_STUDENT_PREFIX_REQUIRED")
        identities.add(user.get("id"))
        status, llm, _ = http_request(base, "/api/v1/settings/llm", token, timeout=timeout)
        if status != 200 or not isinstance(llm, dict) or llm.get("mode") != "mock":
            raise ProbeError("SYNTHETIC_STUDENT_MOCK_MODE_REQUIRED")
    return len(identities)


def synthetic_pdf(size):
    """A one-page PDF with exact byte length and valid offsets; no input file."""
    if not 1024 <= size <= 25 * 1024 * 1024:
        raise ProbeError("PDF_SIZE_OUT_OF_RANGE")
    def build(padding):
        content = b"BT /F1 12 Tf 50 750 Td (M4B3 SYNTHETIC ONLY) Tj ET\n" + b"%" + b"x" * padding + b"\n"
        objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                   b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                   b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream"]
        data = bytearray(b"%PDF-1.4\n%M4B3-SYNTHETIC\n")
        offsets = [0]
        for number, obj in enumerate(objects, 1):
            offsets.append(len(data)); data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
        xref = len(data)
        data.extend(b"xref\n0 6\n0000000000 65535 f \n")
        for offset in offsets[1:]:
            data.extend(f"{offset:010d} 00000 n \n".encode())
        data.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        return bytes(data)
    padding = size - len(build(0))
    for _ in range(8):
        data = build(padding)
        delta = size - len(data)
        if delta == 0:
            return data
        padding += delta
    raise ProbeError("PDF_SIZE_CONSTRUCTION_FAILED")


def websocket_worker(index, token, args, stop, evidence, room_id=None):
    cursor, reconnects = 0, 0
    while not stop.is_set():
        ws = None
        expected_fault = False
        started = time.perf_counter()
        try:
            target = args.url
            if room_id is not None:
                parts = urlsplit(target)
                query = parse_qs(parts.query, keep_blank_values=True)
                query["room_id"] = [str(room_id)]
                target = urlunsplit((parts.scheme, parts.netloc, parts.path,
                                     urlencode(query, doseq=True), parts.fragment))
            url, room_id = room_url(target, token, args.timeout, cursor=cursor)
            ws = WebSocket(url, token, args.timeout)
            sync = synchronize(ws, http_base(url), token, room_id, cursor, args.timeout)
            cursor = sync["cursor"]
            evidence.connection(index, True, ws)
            evidence.record("ws", "connect_sync", index, "ok", (time.perf_counter() - started) * 1000,
                            sync["ws_events"] + sync["rest_events"], "degraded" if sync["degraded"] else "")
            evidence.record("ws", "sync_has_more", index, "observed" if sync["has_more_observed"] else "not_observed", count=sync["rest_pages"])
            next_ping = time.monotonic()
            next_message = time.monotonic() + (index % max(1, int(args.message_interval)))
            while not stop.is_set():
                if time.monotonic() >= next_ping:
                    ws.send_json({"type": "ping"}); next_ping = time.monotonic() + args.heartbeat_seconds
                if args.message_interval and time.monotonic() >= next_message:
                    ws.send_json({"type": "message.create", "text": "M4B3 synthetic local load", "client_message_id": "m4b3-" + uuid4().hex})
                    next_message = time.monotonic() + args.message_interval
                if not ws.readable(min(0.5, args.timeout)):
                    continue
                event = ws.receive_json(args.timeout)
                kind = event["type"]
                if kind == "ping":
                    ws.send_json({"type": "pong"})
                elif kind == "pong":
                    evidence.record("ws", "pong", index, "ok")
                    evidence.progress("pong", index)
                elif kind == "sync.resync_required":
                    evidence.record("ws", "resync", index, "observed")
                    break
                elif kind == "event":
                    seq = event.get("seq")
                    if type(seq) is not int:
                        raise ProbeError("INVALID_EVENT_SEQ")
                    if seq <= cursor:
                        continue  # REST compensation may race an in-flight WS event.
                    if seq != cursor + 1:
                        page = compensate(http_base(url), token, room_id, cursor, args.timeout)
                        cursor = page["cursor"]
                        evidence.record("ws", "rest_gap_compensation", index, "ok", count=page["events"])
                    else:
                        cursor = seq
                    evidence.record("ws", "event", index, "ok", count=1)
                    evidence.observed(index, seq)
                elif kind == "error":
                    raise ProbeError("WS_ERROR_" + safe_code(event.get("code", "UNKNOWN")))
                elif kind == "message.ack":
                    evidence.record("ws", "message_ack", index, "ok", count=1)
                    evidence.acknowledged(index, event.get("message", {}).get("room_seq"))
                elif kind == "presence":
                    online, degraded = event.get("online"), event.get("degraded")
                    evidence.record("ws", "presence", index, "degraded" if degraded else "observed",
                                    count=online if type(online) is int else -1)
        except (ProbeError, OSError, ValueError, TypeError) as error:
            # Main shuts down active sockets only after setting stop.  Those
            # read/write errors are expected teardown, not workload failures.
            if not stop.is_set():
                expected_fault = evidence.failure("ws", "connection", index, error=error)
        finally:
            evidence.connection(index, False)
            if ws is not None:
                ws.close()
        if stop.is_set():
            return
        if not expected_fault and not evidence.redis_fault_active():
            reconnects += 1
        if reconnects > args.max_reconnects:
            evidence.record("ws", "reconnect_limit", index, "failed")
            return
        stop.wait(min(1, args.timeout))


def http_load_worker(kind, index, token, args, stop, evidence):
    base = http_base(args.url)
    conversation_id = None
    if kind == "rag":
        while not stop.is_set() and conversation_id is None:
            expected = False
            try:
                status, result, ms = http_request(base, "/api/v1/conversations", token, method="POST",
                    payload={"scope": "campus", "title": "M4B3 synthetic load"}, timeout=args.timeout)
                if status != 200:
                    expected = evidence.failure("mixed", "rag_conversation", index, status=status, latency_ms=ms)
                elif not isinstance(result, dict) or type(result.get("id")) is not int:
                    evidence.record("mixed", "rag_conversation", index, "failed", ms, code="CONVERSATION_SCHEMA")
                else:
                    conversation_id = result["id"]
                    evidence.record("mixed", "rag_conversation", index, "ok", ms)
                    break
            except (ProbeError, OSError, ValueError, TypeError) as error:
                expected = evidence.failure("mixed", "rag_conversation", index, error=error)
            if not expected:
                return
            stop.wait(min(1, args.request_interval))
    while not stop.is_set():
        try:
            path = "/api/v1/admin/rag-metrics?days=1" if kind == "metrics" else f"/api/v1/conversations/{conversation_id}/messages"
            payload = None if kind == "metrics" else {"content": "M4B3 合成压测：学籍登记应如何办理？", "client_request_id": "m4b3-" + uuid4().hex}
            status, value, ms = http_request(base, path, token, method="GET" if kind == "metrics" else "POST", payload=payload, timeout=args.timeout)
            ok = status == 200 and isinstance(value, dict)
            if ok and kind == "rag":
                assistant = value.get("assistant", {})
                ok = isinstance(assistant, dict) and assistant.get("answer_status") in {"answered", "refused", "clarify"}
            if ok:
                evidence.record("mixed", kind, index, "ok", ms)
                if kind == "rag":
                    evidence.progress("rag", index)
            elif status != 200:
                evidence.failure("mixed", kind, index, status=status, latency_ms=ms)
            else:
                evidence.record("mixed", kind, index, "failed", ms, code="RAG_SCHEMA" if kind == "rag" else "METRICS_SCHEMA")
        except (ProbeError, OSError, ValueError, TypeError) as error:
            evidence.failure("mixed", kind, index, error=error)
        if kind == "metrics":
            return  # Freeze: five concurrent dashboard requests, not a sustained 5-worker flood.
        stop.wait(args.request_interval)


def verify_redis_recovery(args, tokens, evidence, timeout):
    """Require new post-window network success and live load-client progress."""
    started = time.monotonic()
    deadline = started + max(0, timeout)
    result = {"status": "failed", "ready": False, "ws": False, "rag": False, "clients_recovered": False}
    conversation = None
    def request_budget():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        return min(args.timeout, remaining)
    while time.monotonic() < deadline:
        try:
            status, value, _ = http_request(http_base(args.url), "/health/ready", timeout=request_budget())
            result["ready"] = status == 200 and isinstance(value, dict)
            if status not in {200, 503} or (status == 200 and not isinstance(value, dict)):
                result["code"] = "RECOVERY_READINESS_HTTP_OR_SCHEMA"
                break
            if result["ready"] and not result["ws"]:
                ws_result = probe(args.url, tokens[0], request_budget())
                result["ws"] = ws_result.get("status") == "passed" and ws_result.get("authenticated_pong") is True
            if result["ready"] and not result["rag"]:
                if conversation is None:
                    status, value, _ = http_request(http_base(args.url), "/api/v1/conversations", tokens[0], method="POST",
                        payload={"scope": "campus", "title": "M4B3 synthetic Redis recovery"}, timeout=request_budget())
                    if status == 200 and isinstance(value, dict) and type(value.get("id")) is int:
                        conversation = value["id"]
                    elif status != 503:
                        result["code"] = "RECOVERY_CONVERSATION_HTTP_OR_SCHEMA"
                        break
                if conversation is not None:
                    status, value, _ = http_request(http_base(args.url), f"/api/v1/conversations/{conversation}/messages", tokens[0],
                        method="POST", payload={"content": "M4B3 synthetic recovery question", "client_request_id": "m4b3-" + uuid4().hex}, timeout=request_budget())
                    assistant = value.get("assistant") if isinstance(value, dict) else None
                    result["rag"] = status == 200 and isinstance(assistant, dict) and assistant.get("answer_status") in {"answered", "refused", "clarify"}
                    if not result["rag"] and status != 503:
                        result["code"] = "RECOVERY_RAG_HTTP_OR_SCHEMA"
                        break
            result["clients_recovered"] = evidence.recovered_clients(started, args.ws_clients, args.rag_clients)
            if all(result[key] for key in ("ready", "ws", "rag", "clients_recovered")):
                result["status"] = "recovered"
                break
        except (ProbeError, OSError, ValueError, TypeError) as error:
            if not transient_redis_error(error):
                result["code"] = error.code if isinstance(error, ProbeError) else type(error).__name__
                break
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    evidence.record("mixed", "redis_recovery", 0, "ok" if result["status"] == "recovered" else "failed",
                    code=result.get("code", "" if result["status"] == "recovered" else "REDIS_RECOVERY_TIMEOUT"))
    return result


def fault_readiness(args, evidence, stop):
    while not stop.is_set():
        try:
            status, value, ms = http_request(http_base(args.url), "/health/ready", timeout=min(1, args.timeout))
            if status == 200 and isinstance(value, dict):
                evidence.record("mixed", "readiness", 0, "ok", ms)
            elif status == 200:
                evidence.record("mixed", "readiness", 0, "failed", ms, code="READINESS_SCHEMA")
            else:
                evidence.failure("mixed", "readiness", 0, status=status, latency_ms=ms)
        except (ProbeError, OSError, ValueError, TypeError) as error:
            evidence.failure("mixed", "readiness", 0, error=error)
        stop.wait(1)


def upload_pdf(args, token, evidence, stop):
    data = synthetic_pdf(args.pdf_bytes)
    boundary = "m4b3" + uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nM4B3 synthetic PDF\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"m4b3-synthetic.pdf\"\r\n"
            "Content-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    status, result, ms = http_request(http_base(args.url), "/api/v1/personal-documents", token, method="POST", body=body,
                                     content_type="multipart/form-data; boundary=" + boundary, timeout=args.timeout)
    accepted = status in {200, 202} and isinstance(result, dict)
    evidence.record("mixed", "pdf_upload", 0, "accepted" if accepted else "failed", ms, len(data), f"HTTP_{status}")
    summary = {"status": "accepted" if accepted else "failed", "http_status": status, "bytes": len(data),
               "sha256": hashlib.sha256(data).hexdigest(), "ingestion_completed": False}
    task_id = result.get("task_id") if isinstance(result, dict) else None
    if accepted and type(task_id) is not int:
        summary.update(status="failed", code="PDF_TASK_ID_MISSING")
        evidence.record("mixed", "pdf_task", 0, "failed", code="PDF_TASK_ID_MISSING")
    if accepted and type(task_id) is int:
        deadline = time.monotonic() + args.pdf_poll_seconds
        while time.monotonic() < deadline and not stop.is_set():
            status, task, ms = http_request(http_base(args.url), f"/api/v1/personal-documents/tasks/{task_id}", token, timeout=args.timeout)
            state = task.get("status") if isinstance(task, dict) else None
            evidence.record("mixed", "pdf_task", 0, str(state) if state in {"queued", "running", "succeeded", "failed", "dead_letter"} else "unknown", ms, code=f"HTTP_{status}")
            if status != 200 or state in {"failed", "dead_letter"}:
                summary["status"] = "failed"
                break
            if state in {"succeeded", "completed"}:
                summary.update(status="completed", ingestion_completed=True)
                break
            stop.wait(1)
    return summary


def run_command(argv, cwd, evidence_dir, label, timeout, extra_env=None):
    started = time.perf_counter()
    with (evidence_dir / f"{label}.log").open("wb") as output:
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        try:
            result = subprocess.run(argv, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, env=env, timeout=timeout)
            rc, timed_out = result.returncode, False
        except subprocess.TimeoutExpired:
            rc, timed_out = 124, True
    metadata = {"argv": argv, "cwd": str(cwd), "exit_code": rc, "timeout": timed_out,
                "elapsed_seconds": round(time.perf_counter() - started, 3)}
    write_json(evidence_dir / f"{label}.command.json", metadata)
    return metadata


def run_fault_plan(plan_path, root, directory, timeout, phase, evidence=None, args=None, tokens=None):
    """Run explicitly opted-in local fixture hooks without a command shell.

    Hook files are Python fixtures below tmp/m4b3-*; they own fault rollback and
    produce the allowlisted assertions below. A fixture report is retained as
    supplied evidence and is never promoted to independent acceptance.
    """
    path = Path(plan_path).resolve()
    if root / "tmp" not in path.parents or not path.name.startswith("m4b3-"):
        raise ProbeError("FAULT_PLAN_MUST_BE_LOCAL_M4B3_TMP_JSON")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or plan.get("synthetic_local_only") is not True or not isinstance(plan.get("hooks"), list):
        raise ProbeError("INVALID_SYNTHETIC_FAULT_PLAN")
    required = {"reconcile": {"publish_failures": 1, "later_messages": 0, "max_elapsed_ms": 30000},
                "revoke": {"max_elapsed_ms": 3000}, "redis": {"min_outage_seconds": 30}}
    results = []
    deadline = time.monotonic() + timeout
    for index, hook in enumerate(plan["hooks"]):
        if not isinstance(hook, dict) or hook.get("case") not in required or not isinstance(hook.get("argv"), list):
            raise ProbeError("INVALID_FAULT_HOOK")
        expected_phase = "mixed" if hook["case"] == "redis" else "ws"
        if hook.get("phase", expected_phase) != expected_phase:
            raise ProbeError("FAULT_HOOK_PHASE_MISMATCH")
        if expected_phase != phase:
            continue
        argv = hook["argv"]
        if len(argv) < 2 or any(not isinstance(arg, str) for arg in argv):
            raise ProbeError("INVALID_FAULT_HOOK_ARGV")
        script = (root / argv[1]).resolve()
        cwd = (root / hook.get("cwd", "tmp")).resolve()
        report = (directory / hook.get("report", f"hook-{index}.report.json")).resolve()
        if (Path(argv[0]).resolve() != Path(sys.executable).resolve() or root / "tmp" not in script.parents
                or not script.name.startswith("m4b3-") or script.suffix != ".py" or not script.is_file()
                or (cwd != root / "tmp" and root / "tmp" not in cwd.parents) or directory not in report.parents):
            raise ProbeError("FAULT_HOOK_MUST_BE_EXPLICIT_LOCAL_PYTHON_FIXTURE")
        if any(any(word in arg.lower() for word in ("bearer ", "token=", "password=", "secret=", "https://", "ssh", "rclone")) for arg in argv[2:]):
            raise ProbeError("FAULT_HOOK_ARGUMENT_REJECTED")
        report.unlink(missing_ok=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            results.append({"case": hook["case"], "phase": phase, "status": "failed", "code": "FAULT_PHASE_BUDGET_EXHAUSTED"})
            continue
        redis_case = hook["case"] == "redis"
        if redis_case and (evidence is None or args is None or not tokens):
            raise ProbeError("REDIS_HOOK_REQUIRES_LIVE_RECOVERY_CONTEXT")
        monitor_stop, monitor = threading.Event(), None
        try:
            if redis_case:
                evidence.begin_redis_fault(remaining)
                monitor = threading.Thread(target=fault_readiness, args=(args, evidence, monitor_stop), daemon=True)
                monitor.start()
            command = run_command([sys.executable, str(script), *argv[2:]], cwd, directory, f"fault-{index}-{hook['case']}", remaining,
                                  {"M4B3_HOOK_REPORT": str(report), "M4B3_SYNTHETIC_LOCAL_ONLY": "1"})
        finally:
            monitor_stop.set()
            if monitor is not None:
                monitor.join(min(2, args.timeout + 0.1))
            if redis_case:
                evidence.end_fault()
        outcome = {"case": hook["case"], "phase": phase, "command": command, "status": "failed"}
        if command["exit_code"] == 0 and report.is_file():
            data = json.loads(report.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                results.append(outcome)
                continue
            ok = data.get("synthetic_local_only") is True and data.get("case") == hook["case"] and data.get("restored") is True
            if hook["case"] == "reconcile":
                ok &= data.get("publish_failures") == 1 and data.get("later_messages") == 0 and type(data.get("elapsed_ms")) in (int, float) and 0 <= data["elapsed_ms"] <= 30000 and data.get("delivered") is True
            elif hook["case"] == "revoke":
                ok &= type(data.get("elapsed_ms")) in (int, float) and 0 <= data["elapsed_ms"] <= 3000 and data.get("close_code") in {4001, 4003} and data.get("cross_worker") is True
            else:
                ok &= type(data.get("outage_seconds")) in (int, float) and data["outage_seconds"] >= 30 and data.get("ready_status") == 503 and data.get("degraded") is True and data.get("recovered") is True
            outcome["status"] = "fixture_assertions_reported" if ok else "failed"
            outcome["report_path"] = str(report)
        if redis_case:
            recovery_budget = max(0, min(args.timeout + args.heartbeat_seconds + args.request_interval,
                                         deadline - time.monotonic()))
            outcome["recovery"] = verify_redis_recovery(args, tokens, evidence, recovery_budget)
            if outcome["recovery"]["status"] != "recovered":
                outcome["status"] = "failed"
        results.append(outcome)
    return results


def wait_phase(name, seconds, evidence, args, action=None):
    evidence.record(name, "phase_start", 0, "started", count=seconds)
    started = time.monotonic()
    deadline = started + seconds
    hook_seconds = 0
    if action is not None:
        hook_started = time.monotonic()
        action()
        hook_seconds = time.monotonic() - hook_started
    next_check = 0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_check:
            try:
                status, data, ms = http_request(http_base(args.url), "/health/ready", timeout=args.timeout)
                evidence.record(name, "readiness", 0, "ok" if status == 200 and isinstance(data, dict) else "failed", ms, code=f"HTTP_{status}")
            except (ProbeError, OSError, ValueError, TypeError) as error:
                evidence.record(name, "readiness", 0, "failed", code=error.code if isinstance(error, ProbeError) else type(error).__name__)
            next_check = time.monotonic() + 5
        time.sleep(max(0, min(0.25, deadline - time.monotonic())))
    elapsed = time.monotonic() - started
    overrun = max(0, elapsed - seconds)
    evidence.record(name, "phase_end", 0, "completed", count=elapsed,
                    code="PHASE_OVERRUN" if overrun > 1 else "")
    return {"requested_seconds": seconds, "elapsed_seconds": round(elapsed, 3),
            "hook_seconds": round(hook_seconds, 3), "overrun_seconds": round(overrun, 3)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--tokens-env", default="WS_TOKENS")
    parser.add_argument("--admin-token-env", default="ADMIN_TOKEN")
    parser.add_argument("--synthetic-prefix", default="m4b3-")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--synthetic-confirm", action="store_true")
    parser.add_argument("--idle-seconds", type=float, default=600)
    parser.add_argument("--ws-ramp-seconds", type=float, default=10,
                        help="Spread WS starts across this additional ramp before the full WS steady phase")
    parser.add_argument("--ws-seconds", type=float, default=900)
    parser.add_argument("--mixed-seconds", type=float, default=900)
    parser.add_argument("--cooldown-seconds", type=float, default=300)
    parser.add_argument("--ws-clients", type=int, default=200)
    parser.add_argument("--rag-clients", type=int, default=20)
    parser.add_argument("--metrics-clients", type=int, default=5)
    parser.add_argument("--pdf-bytes", type=int, default=25 * 1024 * 1024)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--heartbeat-seconds", type=float, default=20)
    parser.add_argument("--request-interval", type=float, default=7)
    parser.add_argument("--message-interval", type=float, default=20, help="Seconds between per-user synthetic messages; zero disables chat writes")
    parser.add_argument("--max-reconnects", type=int, default=20)
    parser.add_argument("--pdf-poll-seconds", type=float, default=120)
    parser.add_argument("--allow-shared-token", action="store_true", help="Allow fewer users than sockets; presence acceptance remains pending")
    parser.add_argument("--sample-memory", action="store_true")
    parser.add_argument("--verify-backup", action="store_true")
    parser.add_argument("--backup-quiescent-confirm", action="store_true", help="Confirm local synthetic writes are quiescent and temporary restore DB creation allowed")
    parser.add_argument("--fault-plan", help="Opt-in JSON plan of local tmp/m4b3-* Python fixtures; no command shell")
    parser.add_argument("--allow-fault-hooks", action="store_true")
    parser.add_argument("--compose-overlay", default="deploy/docker-compose.stress-2c4g.yml")
    parser.add_argument("--bash", default=os.environ.get("BASH_BIN"), help="Bash executable; Windows auto-detects Git Bash, never the System32 WSL shim")
    parser.add_argument("--backlog-min-events", type=int, default=10001, help="Validate existing synthetic backlog via read-only pagination; never seed production data")
    args = parser.parse_args(argv)
    directory = Path(args.out_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    plan = {"status": "planned", "executed": False, "phases_seconds": {"idle": args.idle_seconds,
            "ws_ramp": args.ws_ramp_seconds, "ws": args.ws_seconds,
            "mixed": args.mixed_seconds, "cooldown": args.cooldown_seconds}, "ws_clients": args.ws_clients,
            "ws_ramp_seconds": args.ws_ramp_seconds,
            "rag_clients": args.rag_clients, "metrics_clients": args.metrics_clients, "pdf_bytes": args.pdf_bytes,
            "manual_pending": ["cross-worker identity/placement", "one PUBLISH failure and <=30s reconcile without later traffic",
                               "<=3s cross-worker revocation", "Redis 30s outage + readiness503 + recovery", "Linux cgroup limits"],
            "acceptance_status": "NOT_RUN", "note": "No cloud, no account creation, no real model/provider calls; faults require separate authorized operator evidence."}
    write_json(directory / "plan.json", plan)
    if not args.execute or not args.synthetic_confirm:
        print(json.dumps({"status": "planned", "executed": False, "code": "REQUIRES_EXECUTE_AND_SYNTHETIC_CONFIRM"}))
        return 2
    evidence = Evidence(directory)
    ws_stop, load_stop = threading.Event(), threading.Event()
    threads, sampler = [], None
    result = {**plan, "status": "blocked", "executed": False,
              "memory_coverage": "requested" if args.sample_memory else "NOT_RUN",
              "backup_coverage": "requested" if args.verify_backup else "NOT_RUN",
              "fault_hook_reports": [], "phase_timing": {}}
    write_json(directory / "manual-checklist.json", {"status": "NOT_RUN", "required_operator_evidence": [
        {"case": "backlog", "action": "Preseed >10000 events in the isolated synthetic fixture before execute", "assert": "WS sync.end.has_more=true and REST compensation contiguous to high water"},
        {"case": "reconcile", "action": "Use a dedicated isolated synthetic room excluded from load traffic; inject exactly one failed Redis PUBLISH and no later room traffic", "assert": "other worker receives durable event within configured 30s reconcile; report owns room-isolation evidence"},
        {"case": "revocation", "action": "Revoke only a dedicated disposable fixture session excluded from WS_TOKENS and ADMIN_TOKEN", "assert": "worker B closes 4001 or forbids runtime action within 3s; fixture sessions are separate from load sessions"},
        {"case": "redis", "action": "In separately authorized local compose fixture interrupt Redis for 30s then restore", "assert": "ready503/degraded=true while down, recovery self heals"},
        {"case": "workers", "action": "Record actual two-worker PIDs and load-balancer routing in operator evidence", "assert": "cross-socket delivery alone does not prove cross-worker placement"},
        {"case": "backup", "action": "Use --verify-backup only on a disposable local synthetic compose project", "assert": "backup command rc0 plus 0014/51/2593/eval ownership+permissions+hash evidence"},
    ]})
    root = Path(__file__).resolve().parents[2]
    try:
        local_url(args.url, websocket=True)
        durations = (args.idle_seconds, args.ws_ramp_seconds, args.ws_seconds, args.mixed_seconds, args.cooldown_seconds)
        if any(not math.isfinite(value) or value < 0 or value > 86400 for value in durations):
            raise ProbeError("INVALID_PHASE_DURATION")
        if not (1 <= args.ws_clients <= 500 and 0 <= args.rag_clients <= 100 and 0 <= args.metrics_clients <= 20):
            raise ProbeError("INVALID_CONCURRENCY")
        if not 0 < args.timeout <= 600 or not 1 <= args.heartbeat_seconds <= 25 or not 0.01 <= args.request_interval <= 600:
            raise ProbeError("INVALID_TIMING")
        if not 0 <= args.max_reconnects <= 1000 or not 0 <= args.pdf_poll_seconds <= 1800 or not (args.message_interval == 0 or 10 <= args.message_interval <= 600):
            raise ProbeError("INVALID_RECONNECT_OR_WRITE_TIMING")
        if args.backlog_min_events < 1 or (args.pdf_bytes != 0 and not 1024 <= args.pdf_bytes <= 25 * 1024 * 1024):
            raise ProbeError("INVALID_BACKLOG_OR_PDF_SIZE")
        if not args.synthetic_prefix or len(args.synthetic_prefix) < 4:
            raise ProbeError("SYNTHETIC_PREFIX_TOO_SHORT")
        if args.verify_backup and not args.backup_quiescent_confirm:
            raise ProbeError("BACKUP_QUIESCENT_CONFIRM_REQUIRED")
        if args.fault_plan and not args.allow_fault_hooks:
            raise ProbeError("FAULT_HOOK_OPT_IN_REQUIRED")
        bash = bash_executable(args.bash) if args.sample_memory or args.verify_backup else None
        tokens = tokens_from_env(args.tokens_env)
        base = http_base(args.url)
        users = require_synthetic(base, tokens, args.synthetic_prefix, args.timeout)
        if users < max(args.ws_clients, args.rag_clients) and not args.allow_shared_token:
            raise ProbeError("DISTINCT_SYNTHETIC_USERS_REQUIRED_OR_EXPLICIT_SHARED_TOKEN")
        admin = os.environ.get(args.admin_token_env, "").strip()
        if args.metrics_clients:
            if not admin:
                raise ProbeError("ADMIN_SYNTHETIC_TOKEN_MISSING")
            status, profile, _ = http_request(base, "/api/v1/auth/me", admin, timeout=args.timeout)
            if (status != 200 or not isinstance(profile, dict) or profile.get("user", {}).get("role") != "admin"
                    or not str(profile.get("user", {}).get("username", "")).startswith(args.synthetic_prefix)):
                raise ProbeError("SYNTHETIC_ADMIN_REQUIRED")
        result.update(executed=True, status="running", distinct_users=users)
        _, room = room_url(args.url, tokens[0], args.timeout)
        result["ws_room_id"] = room
        backlog = compensate(base, tokens[0], room, 0, args.timeout)
        result["backlog"] = {**backlog, "minimum": args.backlog_min_events,
            "status": "observed" if backlog["events"] >= args.backlog_min_events and backlog["has_more_observed"] else "pending_insufficient_synthetic_backlog"}
        if args.sample_memory:
            overlay = (root / args.compose_overlay).resolve()
            if root not in overlay.parents or not overlay.is_file():
                raise ProbeError("LOCAL_COMPOSE_OVERLAY_REQUIRED")
            stop_file = directory / "memory.stop"
            stop_file.unlink(missing_ok=True)
            cmd = [bash, (root / "deploy/scripts/mem_sample.sh").as_posix(), "--label", "load", "--interval", "5", "--out-dir", (directory / "memory").as_posix(), "--stop-file", stop_file.as_posix()]
            sampler_log = (directory / "memory-process.log").open("wb")
            # Never starts services; sampler must accept this local overlay env.
            env = {**os.environ, "STRESS_COMPOSE_FILE": str(overlay)}
            ready = directory / "memory/load.ready"
            ready.unlink(missing_ok=True)
            sampler = subprocess.Popen(cmd, cwd=root, stdout=sampler_log, stderr=subprocess.STDOUT, env=env)
            result["memory_command"] = cmd
            sampler_deadline = time.monotonic() + min(30, args.timeout)
            while not ready.exists() and time.monotonic() < sampler_deadline and sampler.poll() is None:
                time.sleep(0.1)
            if not ready.exists():
                raise ProbeError("MEMORY_SAMPLER_NOT_READY")
        result["phase_timing"]["idle"] = wait_phase("idle", args.idle_seconds, evidence, args)
        result["ws_ramp"] = {"requested_seconds": args.ws_ramp_seconds, "clients_started": 0}
        def start_ws_clients():
            started = time.monotonic()
            for index in range(args.ws_clients):
                delay = started + index * args.ws_ramp_seconds / args.ws_clients - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                thread = threading.Thread(target=websocket_worker,
                    args=(index, tokens[index % len(tokens)], args, ws_stop, evidence),
                    kwargs={"room_id": room}, daemon=True)
                thread.start(); threads.append(thread)
                result["ws_ramp"]["clients_started"] += 1
                evidence.record("ws_ramp", "client_start", index, "started", count=room)
        result["phase_timing"]["ws_ramp"] = wait_phase("ws_ramp", args.ws_ramp_seconds, evidence, args, start_ws_clients)
        result["ws_ramp"]["elapsed_seconds"] = result["phase_timing"]["ws_ramp"]["elapsed_seconds"]
        with evidence.lock:
            result["ws_ramp"]["active_at_steady_start"] = len(evidence.active)
        def phase_faults(phase, seconds):
            result["fault_hook_reports"].extend(run_fault_plan(args.fault_plan, root, directory,
                max(0.001, min(600, seconds)), phase, evidence, args, tokens))
        ws_action = (lambda: phase_faults("ws", args.ws_seconds)) if args.fault_plan else None
        result["phase_timing"]["ws"] = wait_phase("ws", args.ws_seconds, evidence, args, ws_action)
        for index in range(args.rag_clients):
            thread = threading.Thread(target=http_load_worker, args=("rag", index, tokens[index % len(tokens)], args, load_stop, evidence), daemon=True)
            thread.start(); threads.append(thread)
        def start_metrics_pdf():
            for index in range(args.metrics_clients):
                thread = threading.Thread(target=http_load_worker, args=("metrics", index, admin, args, load_stop, evidence), daemon=True)
                thread.start(); threads.append(thread)
            if not args.pdf_bytes:
                return
            def pdf_job():
                try:
                    result["pdf"] = upload_pdf(args, tokens[0], evidence, load_stop)
                except (ProbeError, OSError, ValueError, TypeError) as error:
                    result["pdf"] = {"status": "failed", "ingestion_completed": False,
                                     "code": error.code if isinstance(error, ProbeError) else type(error).__name__}
                    evidence.record("mixed", "pdf_upload", 0, "failed", code=result["pdf"]["code"])
            thread = threading.Thread(target=pdf_job, daemon=True)
            thread.start(); threads.append(thread)
        def mixed_faults_then_metrics():
            deadline = time.monotonic() + args.mixed_seconds
            # RAG must already have succeeded on each live worker before Redis
            # is interrupted; a setup failure cannot become an expected fault.
            setup_deadline = min(deadline, time.monotonic() + args.timeout + args.heartbeat_seconds + args.request_interval)
            while not evidence.recovered_clients(0, args.ws_clients, args.rag_clients) and time.monotonic() < setup_deadline:
                time.sleep(min(0.05, max(0, setup_deadline - time.monotonic())))
            if not evidence.recovered_clients(0, args.ws_clients, args.rag_clients):
                evidence.record("mixed", "fault_setup", 0, "failed", code="LIVE_WS_RAG_NOT_READY")
                return
            phase_faults("mixed", max(0, deadline - time.monotonic()))
            if any(row["status"] == "failed" for row in result["fault_hook_reports"]):
                return
            start_metrics_pdf()
        if not args.fault_plan:
            start_metrics_pdf()
        mixed_action = mixed_faults_then_metrics if args.fault_plan else None
        result["phase_timing"]["mixed"] = wait_phase("mixed", args.mixed_seconds, evidence, args, mixed_action)
        load_stop.set(); ws_stop.set()
        evidence.interrupt_sockets()
        join_deadline = time.monotonic() + args.timeout + 2
        for thread in threads:
            thread.join(max(0, join_deadline - time.monotonic()))
        result["threads_remaining"] = sum(thread.is_alive() for thread in threads)
        result["phase_timing"]["cooldown"] = wait_phase("cooldown", args.cooldown_seconds, evidence, args)
        if args.verify_backup:
            result["backup"] = run_command([bash, (root / "deploy/scripts/backup.sh").as_posix(), "--verify-restore", "--no-remote"], root, directory, "backup-verify", 1800)
        metrics = [row[5] for row in evidence.rows if row[2] == "metrics" and row[4] == "ok"]
        metrics.sort()
        p95 = metrics[math.ceil(0.95 * len(metrics)) - 1] if metrics else None
        result["metrics_latency"] = {"p95_ms": p95, "samples": len(metrics), "limit_ms": 1000,
            "status": "passed" if p95 is not None and p95 <= 1000 else "failed" if p95 is not None else "pending_no_samples"}
        result["failed_operations"] = sum(row[4] == "failed" for row in evidence.rows)
        result["ws_connected_clients"] = len({row[3] for row in evidence.rows if row[2] == "connect_sync" and row[4] == "ok"})
        result["peak_active_ws"] = evidence.peak_active
        result["cross_socket_broadcast_observations"] = evidence.broadcast_observations
        result["backlog_ws_has_more_observed"] = any(row[2] == "sync_has_more" and row[4] == "observed" for row in evidence.rows)
        result["status"] = "completed_with_pending_acceptance" if not result["failed_operations"] and not result["threads_remaining"] else "failed"
        if (p95 is not None and p95 > 1000) or (args.metrics_clients and len(metrics) != args.metrics_clients) or result["peak_active_ws"] != args.ws_clients:
            result.update(status="failed", code="LOAD_OR_METRICS_CRITERIA_FAILED")
        if args.pdf_bytes and result.get("pdf", {}).get("status") not in {"accepted", "completed"}:
            result.update(status="failed", code="PDF_INGESTION_FAILED")
        if args.verify_backup and result.get("backup", {}).get("exit_code") != 0:
            result.update(status="failed", code="BACKUP_VERIFICATION_FAILED")
        if any(row["status"] == "failed" for row in result.get("fault_hook_reports", [])):
            result.update(status="failed", code="FAULT_FIXTURE_ASSERTIONS_FAILED")
        result["acceptance_status"] = "PARTIAL" if result["status"] != "failed" else "FAILED"
    except (ProbeError, OSError, ValueError, TypeError) as error:
        result.update(status="blocked" if not result["executed"] else "failed", code=error.code if isinstance(error, ProbeError) else type(error).__name__)
    finally:
        load_stop.set(); ws_stop.set()
        evidence.interrupt_sockets()
        join_deadline = time.monotonic() + args.timeout + 2
        for thread in threads:
            thread.join(max(0, join_deadline - time.monotonic()))
        if sampler is not None:
            (directory / "memory.stop").touch()
            try:
                result["memory_exit_code"] = sampler.wait(timeout=40)
            except subprocess.TimeoutExpired:
                sampler.terminate()
                try:
                    sampler.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    sampler.kill(); sampler.wait(timeout=5)
                result["memory_exit_code"] = 124
            sampler_log.close()
            summary = directory / "memory/load.summary.json"
            if summary.is_file():
                try:
                    memory = json.loads(summary.read_text(encoding="utf-8-sig"))
                    result["memory_summary"] = memory
                    if result.get("memory_exit_code") not in {0, 3} or memory.get("b3_working_set_passed") is not True:
                        result.update(status="failed", acceptance_status="FAILED", code="MEMORY_SAMPLER_FAILED")
                except (OSError, ValueError):
                    result.update(memory_summary_status="failed_invalid_json", status="failed", acceptance_status="FAILED")
            else:
                result.update(memory_summary_status="pending_missing_summary", status="failed", acceptance_status="FAILED")
        evidence.close()
        write_json(directory / "summary.json", result)
    print(json.dumps({key: result[key] for key in ("status", "executed", "code") if key in result}))
    return {"failed": 1, "blocked": 2, "completed_with_pending_acceptance": 3}.get(result["status"], 0)


if __name__ == "__main__":
    sys.exit(main())
