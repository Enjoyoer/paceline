# Paceline

Paceline shows how much of each quota you have used, compared with using it evenly until it resets. It is a small local demo: one Rust server, one SQLite file and one read-only page.

It collects nothing by itself. You send it a snapshot, and it keeps only the last one it accepted.

## Run it

You need Linux or macOS, Rust 1.85 or newer, a C compiler and `curl`.

```sh
cargo run --release --locked
```

The first start creates a private data directory at `~/.local/share/paceline` with the database and a random write token. The server prints the path of the token file, never the token.

In a second terminal, from this directory, send the synthetic sample:

```sh
awk '{ printf "Authorization: Bearer %s", $0 }' ~/.local/share/paceline/token |
  curl -q --noproxy '*' --fail-with-body -X PUT http://127.0.0.1:4780/api/snapshot \
    -H @- -H 'Content-Type: application/json' \
    --data-binary @examples/synthetic-snapshot.json
```

`awk` reads the token file and passes the header to `curl` on standard input, so the token is not in any command argument. Keep `-q` as the first option: it makes `curl` ignore your `.curlrc`. `--noproxy '*'` sends the request directly even if proxy variables are set.

Do not add `-v`, `--trace` or `--trace-ascii`, run this under `strace` or another tracer, or send it through a proxy. Any of these can expose the token. Do not paste the token into a command or read it into a shell variable, where shell tracing or history can record it.

Open <http://127.0.0.1:4780/>. The sample uses fixed past dates, so each card says that its quota has since reset. Reload the page after sending a new snapshot.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `PACELINE_PORT` | `4780` | Port on `127.0.0.1` |
| `PACELINE_DATA_DIR` | `~/.local/share/paceline` | Absolute path of the directory for the database and token. See the rules below. |

The data directory must be an absolute path that you trust and own, private to you (mode 700) and outside any Git checkout. Do not use a shared directory, or a path where any part is a symbolic link or can be changed by someone else. Run Paceline as your normal user, never with `sudo` or as root. The server checks the modes of the directory and token file, but not the rest of these rules.

To replace the token, stop the server, delete the token file and start again.

## Snapshots

The format is in [`schema/snapshot.schema.json`](schema/snapshot.schema.json). Leave out account identifiers; none are needed. Set `synthetic` to `true` for made-up values.

- `GET /api/snapshot` returns the stored snapshot, or 204 if there is none.
- `PUT /api/snapshot` replaces it. It needs the write token and accepts at most 64 KiB. Rejected input leaves the stored snapshot unchanged.

Pace is linear and measured when the snapshot was captured:

```text
even pace = (captured_at - window_start) / (window_end - window_start)
gap       = used / limit - even pace
```

## Security

This is a demo. Use it only with synthetic or non-sensitive data: SQLite stores the snapshot as plain, unencrypted text, and reading it over HTTP needs no token.

The server listens only on `127.0.0.1`, accepts only loopback `Host` values and refuses cross-origin requests. The page loads no remote assets and never handles the token. Any user or program on the same computer can read the snapshot. Do not put the server behind a proxy or expose it to a network.

## License

[MIT](LICENSE)
