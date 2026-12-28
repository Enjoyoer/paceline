#!/usr/bin/env python3
"""Send the usage your own command line tools report to a local Paceline server.

Asks Claude Code, Codex and Antigravity through the commands they provide, builds
one snapshot and sends it to 127.0.0.1. It reads no credentials, starts no chat
and calls no web service itself. Use --dry-run to print the snapshot instead.
"""

import argparse
import http.client
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

HOURS_5 = 5 * 60
WEEK = 7 * 24 * 60


class Problem(Exception):
    """A message that is safe to show: never tool output, never the token."""


def ask(command, pick, messages=()):
    """Runs a command in an empty directory and returns the first value that
    pick(reply) finds in its JSON lines. Messages are sent one at a time, each
    after the first waiting for a reply to the one before."""
    waiting = list(messages)
    # Stops Antigravity from updating itself during a read.
    env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    with tempfile.TemporaryDirectory() as empty:
        process = subprocess.Popen(
            command, cwd=empty, env=env, start_new_session=True, text=True,
            encoding="utf-8", errors="replace", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )

        def stop():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass

        def send():
            for message in waiting.pop(0):
                process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        timer = threading.Timer(60, stop)
        timer.start()
        try:
            if waiting:
                send()
            else:
                process.stdin.close()
            for line in process.stdout:
                try:
                    reply = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(reply, dict):
                    continue
                if waiting and "id" in reply and "method" not in reply:
                    send()
                    continue
                found = pick(reply)
                if found is not None:
                    return found
            return None
        finally:
            timer.cancel()
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                stop()
                process.wait()
            process.stdout.close()


def quota(name, label, used, minutes, end):
    """One quota as (name, label, percent used, window minutes, reset time)."""
    if isinstance(used, bool) or not 0 <= used <= 1000 or not math.isfinite(end):
        raise ValueError
    return name, label, round(float(used), 2), int(minutes), round(end)


def iso(text):
    # Python before 3.11 reads neither "Z" nor every length of fraction.
    text = re.sub(r"\.\d+", "", text).replace("Z", "+00:00")
    return datetime.fromisoformat(text).timestamp()


def claude():
    # Structured /usage output arrived in 2.1.273. Older versions are not asked.
    version = subprocess.run(
        ["claude", "--version"], capture_output=True, text=True, timeout=30,
        stdin=subprocess.DEVNULL,
    ).stdout
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (2, 1, 273):
        raise Problem("needs Claude Code 2.1.273 or newer")
    report = ask(
        ["claude", "-p", "/usage", "--output-format", "stream-json", "--verbose",
         "--no-session-persistence", "--safe-mode", "--tools", ""],
        lambda reply: reply.get("usage_report"),
    )
    kinds = {
        "session": ("5-hour", HOURS_5),
        "weekly_all": ("weekly", WEEK),
        "weekly_scoped": ("weekly", WEEK),
    }
    for row in report["rate_limits"]["limits"]:
        if row["kind"] not in kinds or not row["resets_at"]:
            continue
        window, minutes = kinds[row["kind"]]
        scope = row.get("scope") or {}
        part = scope.get("model") or scope.get("surface") or {}
        model = part.get("display_name") or ""
        yield quota(f"claude {window} {model}", " ".join(f"Claude Code {model} {window}".split()), row["percent"], minutes, iso(row["resets_at"]))


def codex():
    start = {"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "paceline_example", "version": "1"}}}
    read = [{"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}]
    result = ask(
        ["codex", "app-server"],
        lambda reply: reply.get("result", {}) if reply.get("id") == 2 else None,
        [[start], read],
    )
    limits = result.get("rateLimitsByLimitId") or {"codex": result["rateLimits"]}
    for limit_id, limit in limits.items():
        for window in (limit.get("primary"), limit.get("secondary")):
            if not window or not window.get("windowDurationMins") or not window.get("resetsAt"):
                continue
            minutes = window["windowDurationMins"]
            length = {HOURS_5: "5-hour", WEEK: "weekly"}.get(minutes, f"{minutes / 60:g}-hour")
            label = f"{limit.get('limitName') or 'Codex'} {length}"
            yield quota(f"codex {length} {limit_id}", label, window["usedPercent"],
                        minutes, window["resetsAt"])


def antigravity():
    data = ask(["agy", "usage", "--json"], lambda reply: reply["command"]["data"])
    windows = {"5h": ("5-hour", HOURS_5), "weekly": ("weekly", WEEK)}
    for group in data["groups"]:
        for bucket in group["buckets"]:
            left = bucket.get("remaining_fraction")
            if bucket.get("window") not in windows or left is None or not bucket.get("reset_time"):
                continue
            window, minutes = windows[bucket["window"]]
            name = group["name"]
            yield quota(f"antigravity {window} {name}", f"Antigravity {name} {window}", (1 - left) * 100, minutes, iso(bucket["reset_time"]))


def collect():
    found = []
    for title, program, read in (
        ("Claude Code", "claude", claude),
        ("Codex", "codex", codex),
        ("Antigravity", "agy", antigravity),
    ):
        if not shutil.which(program):
            print(f"{title}: not installed, skipped.", file=sys.stderr)
            continue
        try:
            rows = list(read())
        except Problem as problem:
            print(f"{title}: {problem}, skipped.", file=sys.stderr)
            continue
        except (ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError,
                subprocess.SubprocessError):
            rows = []
        if not rows:
            print(f"{title}: reported no usage this script can read, skipped.", file=sys.stderr)
        found += rows
    return found


def snapshot(rows):
    now = int(time.time())
    text = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    quotas = {}
    for name, label, used, minutes, end in rows:
        # Skips a window that is already over, or that has no real reset time yet.
        if not now < end <= now + minutes * 60 + 300:
            continue
        key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
        quotas.setdefault(key, {
            "id": key, "label": label[:60], "unit": "percent", "used": used, "limit": 100,
            "window_start": text(min(end - minutes * 60, now)), "window_end": text(end),
        })
    if not quotas:
        raise Problem("No usable source, so nothing was sent.")
    return {"schema_version": 1, "synthetic": False, "captured_at": text(now),
            "quotas": list(quotas.values())[:24]}


def read_token():
    folder = os.environ.get("PACELINE_DATA_DIR") or os.path.expanduser("~/.local/share/paceline")
    try:
        file = os.open(os.path.join(folder, "token"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Problem("Could not open the write token file. Start Paceline once first.") from None
    with os.fdopen(file, "rb") as opened:
        info = os.fstat(file)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise Problem("The write token must be your own regular file with mode 600.")
        token = opened.read(100).strip()
    if not re.fullmatch(rb"[0-9a-fA-F]{64}", token):
        raise Problem("The write token file is damaged.")
    return token.decode()


def upload(body, token, port):
    # http.client ignores proxy settings and never follows a redirect.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        connection.request("PUT", "/api/snapshot", body, {
            "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException):
        raise Problem(f"Could not reach Paceline on 127.0.0.1:{port}.") from None
    finally:
        connection.close()
    if status != 204:
        raise Problem(f"Paceline did not accept the snapshot (HTTP {status}).")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the snapshot, send nothing")
    dry_run = parser.parse_args().dry_run
    port = os.environ.get("PACELINE_PORT", "4780")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) < 65536:
        raise Problem("PACELINE_PORT must be a port number.")
    token = None if dry_run else read_token()
    result = snapshot(collect())
    if dry_run:
        print(json.dumps(result, indent=2))
        return
    upload(json.dumps(result), token, int(port))
    print(f"Sent {len(result['quotas'])} quotas to Paceline.")


if __name__ == "__main__":
    try:
        main()
    except Problem as problem:
        sys.exit(str(problem))
