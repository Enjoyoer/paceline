# Paceline

Paceline shows how much of each quota you have used, compared with using it evenly until it resets. It is a small local demo: one Rust server, one SQLite file and one read-only page.

## Try it

You need Linux or macOS, Rust 1.85 or newer and a C compiler.

```sh
cargo run --release --locked -- --demo
```

Open <http://127.0.0.1:4780/>. You see made-up quotas with 7 days of made-up history. Demo mode keeps everything in memory, writes no files and accepts no uploads. Stop it with Ctrl+C.

## Use your own data

Stop the demo, then start the server without `--demo`:

```sh
cargo run --release --locked
```

The first start creates a private data directory at `~/.local/share/paceline` with the database and a random write token. The server prints the path of the token file, never the token.

The server collects nothing by itself. It shows the snapshots you send it.

### From Claude Code, Codex and Antigravity

[`examples/collect.py`](examples/collect.py) is optional and needs only Python 3.9 or newer. It asks the tools you have installed for their usage, using their own commands, and sends one snapshot to `127.0.0.1`. Look at the result first, then send it:

```sh
python3 examples/collect.py --dry-run
python3 examples/collect.py
```

| Tool | Command it runs | Needs |
| --- | --- | --- |
| Claude Code | `claude -p /usage` | 2.1.273 or newer, signed in with a Claude plan |
| Codex | `codex app-server`, method `account/rateLimits/read` | Signed in with ChatGPT |
| Antigravity | `agy usage --json` | 1.5.22 or newer, signed in with a Google account |

The script starts no chat, reads no credential files and sends no account name, email or plan. The tools use their own sign-in and contact their own services. A tool that is missing or reports nothing is skipped, and so is a limit without a reset time. If none reports usage, nothing is sent. These outputs can change: Claude Code marks its format and Codex its `app-server` command as experimental, and Antigravity does not document its JSON layout.

Each run adds one reading. Run it as often as you want points on the trend.

### From anything else

In a second terminal, from this directory, send the synthetic sample with `curl`:

```sh
awk '{ printf "Authorization: Bearer %s", $0 }' ~/.local/share/paceline/token |
  curl -q --noproxy '*' --fail-with-body -X PUT http://127.0.0.1:4780/api/snapshot \
    -H @- -H 'Content-Type: application/json' \
    --data-binary @examples/synthetic-snapshot.json
```

`awk` reads the token file and passes the header to `curl` on standard input, so the token is not in any command argument. Keep `-q` as the first option: it makes `curl` ignore your `.curlrc`. `--noproxy '*'` sends the request directly even if proxy variables are set.

Do not add `-v`, `--trace` or `--trace-ascii`, run this under `strace` or another tracer, or send it through a proxy. Any of these can expose the token. Do not paste the token into a command or read it into a shell variable, where shell tracing or history can record it.

Open <http://127.0.0.1:4780/>. The sample uses fixed past dates, so each card says that its quota has since reset and has no 7-day trend. Reload the page after sending a new snapshot.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `PACELINE_PORT` | `4780` | Port on `127.0.0.1` |
| `PACELINE_DATA_DIR` | `~/.local/share/paceline` | Absolute path of the directory for the database and token. See the rules below. |
| `PACELINE_HTTPS_HOST` | Not set | One extra host name that may read the page over HTTPS. See [Phone access](#phone-access). |

The data directory must be an absolute path that you trust and own, private to you (mode 700) and outside any Git checkout. Do not use a shared directory, or a path where any part is a symbolic link or can be changed by someone else. Run Paceline as your normal user, never with `sudo` or as root. The server checks the modes of the directory and token file, but not the rest of these rules.

To replace the token, stop the server, delete the token file and start again.

## Snapshots

The format is in [`schema/snapshot.schema.json`](schema/snapshot.schema.json). Leave out account identifiers; none are needed. Set `synthetic` to `true` for made-up values.

- `GET /api/snapshot` returns the latest snapshot, or 204 if there is none.
- `PUT /api/snapshot` replaces it and adds it to the history. It needs the write token and accepts at most 64 KiB. Rejected input changes nothing. A repeated `captured_at` replaces the latest snapshot but adds nothing to the history.
- `GET /api/history` returns the last 7 days as a list, oldest first, with at most one snapshot per half hour.

The history has no edit or delete route, and the database keeps every reading until you delete it. To erase everything, stop the server and delete the `paceline.sqlite3` files in the data directory.

Pace is linear and measured when the snapshot was captured:

```text
even pace = (captured_at - window_start) / (window_end - window_start)
gap       = used / limit - even pace
```

## Phone access

[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) can show the page to other devices in your tailnet. Use this computer's full Tailscale name:

```sh
tailscale serve --bg 4780
tailscale serve status
PACELINE_HTTPS_HOST=my-computer.my-tailnet.ts.net cargo run --release --locked
```

Then open `https://my-computer.my-tailnet.ts.net/` on your phone.

**There is no login for reading.** Anyone your tailnet lets reach this computer can see the data, including people you shared it with. Serve is private to your tailnet. Never use Tailscale Funnel, which would put the page on the public internet.

The server still listens only on `127.0.0.1`. Uploads through the extra name are refused, even with the token.

To turn it off, run `tailscale serve --https=443 off` and start the server without `PACELINE_HTTPS_HOST`.

## Security

This is a demo without user accounts. Real usage data shows which tools you use, how heavily, and when you work. SQLite stores every reading as plain, unencrypted text, and reading over HTTP needs no token. Any user or program on the same computer can read it.

The server listens only on `127.0.0.1` and refuses unknown `Host` values and cross-origin requests. It accepts writes only from this computer and only with the token. The page loads no remote assets and never handles the token. Apart from Tailscale Serve as described above, do not put the server behind a proxy or expose it to a network.

## License

[MIT](LICENSE)
