#!/usr/bin/env python3
"""Send the usage your own command line tools report to a local Paceline server.

Asks Claude Code, Codex and Antigravity through the commands they provide, builds
one snapshot and sends it to 127.0.0.1. It reads no credentials, starts no chat
and calls no web service itself; the tools contact their own services. Use
--dry-run to print the snapshot instead of sending it.
"""

import argparse
import http.client
import json
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

HOURS_5 = 5 * 60
WEEK = 7 * 24 * 60
MAX_OUTPUT = 1024 * 1024
MAX_LINE = 256 * 1024
MAX_ROWS = 20

# Everything a snapshot can name. Text from a tool is only compared with these
# tables and never copied, so an unexpected name cannot reach the snapshot.
CLAUDE = {
    ("session", None): ("claude-5-hour", "Claude Code 5-hour", HOURS_5),
    ("weekly_all", None): ("claude-weekly", "Claude Code weekly", WEEK),
    ("weekly_scoped", "Fable"): ("claude-weekly-fable", "Claude Code Fable weekly", WEEK),
    ("weekly_scoped", "Opus"): ("claude-weekly-opus", "Claude Code Opus weekly", WEEK),
    ("weekly_scoped", "Sonnet"): ("claude-weekly-sonnet", "Claude Code Sonnet weekly", WEEK),
}
CODEX = {
    HOURS_5: ("codex-5-hour", "Codex 5-hour", HOURS_5),
    WEEK: ("codex-weekly", "Codex weekly", WEEK),
}
ANTIGRAVITY = {
    ("Gemini Models", "5h"): ("antigravity-gemini-5-hour", "Antigravity Gemini 5-hour", HOURS_5),
    ("Gemini Models", "weekly"): ("antigravity-gemini-weekly", "Antigravity Gemini weekly", WEEK),
    ("Claude and GPT models", "5h"): (
        "antigravity-other-5-hour", "Antigravity Claude and GPT 5-hour", HOURS_5),
    ("Claude and GPT models", "weekly"): (
        "antigravity-other-weekly", "Antigravity Claude and GPT weekly", WEEK),
}


class Problem(Exception):
    """A message that is safe to show: never tool output, never the token."""


def ask(command, pick, first=None):
    """Runs a command in an empty directory and returns the first value that
    pick(line, send) finds in its output lines. Time and output are limited, and
    the command's process group is always ended."""
    # Stops Antigravity from updating itself during a read.
    env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    with tempfile.TemporaryDirectory() as empty:
        process = subprocess.Popen(
            command, cwd=empty, env=env, start_new_session=True, bufsize=0,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )

        def send(*messages):
            process.stdin.write(b"".join(json.dumps(m).encode() + b"\n" for m in messages))

        try:
            deadline = time.monotonic() + 60
            found, total, rest = None, 0, b""
            if first:
                send(first)
            else:
                process.stdin.close()
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([process.stdout], [], [], left)[0]:
                    if found is None:
                        raise Problem("took too long")
                    return found
                chunk = os.read(process.stdout.fileno(), 65536)
                total += len(chunk)
                *lines, rest = (rest + chunk).split(b"\n")
                if not chunk:
                    lines = [rest]
                if total > MAX_OUTPUT or max(map(len, [*lines, rest])) > MAX_LINE:
                    raise Problem("sent too much output")
                for line in lines:
                    if found is None:
                        found = pick(line, send)
                        if found is not None:
                            # Gives the command a moment to finish by itself.
                            process.stdin.close()
                            deadline = min(deadline, time.monotonic() + 5)
                if not chunk:
                    return found
        finally:
            # Before wait(), so the group id cannot belong to anyone else yet.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.wait()
            process.stdin.close()
            process.stdout.close()


def parse(line):
    try:
        reply = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return reply if isinstance(reply, dict) else {}


def rows(value):
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise ValueError
    return value


def number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError
    return value


def iso(text):
    """Unix time from an RFC 3339 text. Fractions of a second are dropped."""
    match = re.fullmatch(
        r"([0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2})(?:\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})",
        text)
    if not match:
        raise ValueError
    return int(datetime.fromisoformat(match[1] + match[2].replace("Z", "+00:00")).timestamp())


# Each reader below yields (known limit or None, percent used, reset time).


def claude():
    # Structured /usage output arrived in 2.1.273. Older versions are not asked.
    version = ask(
        ["claude", "--version"],
        lambda line, send: re.match(rb"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})\b", line))
    if not version or tuple(map(int, version.groups())) < (2, 1, 273):
        raise Problem("needs Claude Code 2.1.273 or newer")
    report = ask(
        ["claude", "-p", "/usage", "--output-format", "stream-json", "--verbose",
         "--no-session-persistence", "--safe-mode", "--tools", ""],
        lambda line, send: parse(line).get("usage_report"),
    )
    for row in rows(report["rate_limits"]["limits"]):
        scope = row.get("scope") or {}
        part = scope.get("model") or scope.get("surface") or {}
        known = CLAUDE.get((row["kind"], part.get("display_name")))
        if known is None:
            yield None, 0, 0
        elif row["resets_at"] is not None:
            yield known, number(row["percent"], 0, 1000), iso(row["resets_at"])


def codex():
    asked = []

    def pick(line, send):
        reply = parse(line)
        # Skips notifications and requests that come from the server.
        if "method" in reply or type(reply.get("id")) is not int:
            return None
        if reply["id"] != (2 if asked else 1):
            return None
        if not isinstance(reply.get("result"), dict):
            raise Problem("did not answer the request")
        if asked:
            return reply["result"]
        asked.append(True)
        send({"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"})
        return None

    result = ask(["codex", "app-server"], pick, {
        "id": 1, "method": "initialize",
        "params": {"clientInfo": {"name": "paceline_example", "version": "1"}}})
    limits = result.get("rateLimitsByLimitId") or {"codex": result["rateLimits"]}
    if set(limits) != {"codex"}:
        yield None, 0, 0
    limit = limits.get("codex") or {}
    for window in (limit.get("primary"), limit.get("secondary")):
        if not window:
            continue
        known = CODEX.get(window.get("windowDurationMins"))
        if known is None:
            yield None, 0, 0
        elif window.get("resetsAt") is not None:
            yield known, number(window["usedPercent"], 0, 1000), int(number(window["resetsAt"], 0, 1e11))


def antigravity():
    reply = ask(["agy", "usage", "--json"], lambda line, send: parse(line).get("command"))
    for group in rows(reply["data"]["groups"]):
        for bucket in rows(group["buckets"]):
            known = ANTIGRAVITY.get((group["name"], bucket.get("window")))
            left = bucket.get("remaining_fraction")
            if known is None:
                yield None, 0, 0
            elif left is not None and bucket.get("reset_time") is not None:
                yield known, 100 - number(left, 0, 1) * 100, iso(bucket["reset_time"])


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
            limits = list(read())
        except Problem as problem:
            print(f"{title}: {problem}, skipped.", file=sys.stderr)
            continue
        except (ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
            limits = []
        usable = [limit for limit in limits if limit[0]]
        if len(usable) < len(limits):
            print(f"{title}: some limits were not recognized and are left out.", file=sys.stderr)
        if not usable:
            print(f"{title}: reported no usage this script can read, skipped.", file=sys.stderr)
        found += usable
    return found


def snapshot(limits):
    now = int(time.time())
    text = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    quotas = {}
    for (key, label, minutes), used, end in limits:
        # Skips a window that is already over, or that has no real reset time yet.
        if not now < end <= now + minutes * 60 + 300:
            continue
        quotas.setdefault(key, {
            "id": key, "label": label, "unit": "percent", "used": round(used, 2), "limit": 100,
            "window_start": text(min(end - minutes * 60, now)), "window_end": text(end),
        })
    if not quotas:
        raise Problem("No usable source, so nothing was sent.")
    return {"schema_version": 1, "synthetic": False, "captured_at": text(now),
            "quotas": list(quotas.values())}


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
