# Safe Match intermediary

Investigators who hold the same or similar images rarely know about each other. The
UMass Safe Matching service connects them by comparing **essays**: short text
descriptions of images that RescueBox writes and strips of personal information. This
service is the only part of RescueBox that talks to UMass. It holds the agency's
credentials, queues uploads so that ingestion never waits on the network, and answers
similarity queries. RescueBox code calls it on `127.0.0.1` through the Safe Match SDK,
`rb.lib.safe_match`, the same way the frontend calls the backend.

## What leaves this machine

Nothing is sent until an administrator unlocks the service with UMass credentials.
After that:

- **Each upload sends:** an essay (already redacted by RescueBox), the file's SHA-256
  hash, the investigator's email address and, optionally, the file name.
- **Each query sends:** an essay. It returns the hashes, similarity distances,
  investigator emails and file names of similar files that others hold.

Evidence files and images never leave, and UMass never returns essays.

## Enable it (administrators)

1. **Get credentials.** Ask the UMass Safe Matching operator for credentials for this
   server. They run `tools/clients.py create "<agency, contact>"` in semantic-match-api
   and give you a JSON file through a secret store. New credentials work only after UMass
   redeploys its service; until then the status shows `unauthorized`.
2. **Start the service** from the repository root with `bash startup/safe_match_start.sh`.
   It builds and starts the `rb-safe-match` container, then asks for the credentials.
   Paste the JSON and press Enter; nothing you paste is shown.
3. **Check it:** `curl http://127.0.0.1:8090/v1/status` should report `"remote": "ok"`.

**The credentials are never saved.** The service keeps them only in memory, so each start
leaves it **locked** until an administrator enters them again. Docker restarts the
container after reboots, and running the start script again also restarts it. To unlock
a running service, or to replace its credentials:

```sh
docker exec -it rb-safe-match python -m safe_match_intermediary.unlock
```

While it is locked, uploads are queued on this machine and nothing is sent to UMass;
queries fail with `locked`. Keep the credentials in a secret store or password manager,
not in a file on this server. The command also reads them from a pipe (use `-i` in
place of `-it`), so a secret store's own command can supply them.

Without Docker, run it in the RescueBox environment instead:
`poetry install --with safe-match`, then `poetry run python -m safe_match_intermediary`.
Unlock it from a second terminal, as the same user, with
`poetry run python -m safe_match_intermediary.unlock`.
The Windows installer does not include the service yet, so RescueBox there reports that
Safe Match is not enabled.

## Configuration

Environment variables, all optional:

| Variable | Default | Purpose |
|---|---|---|
| `RESCUEBOX_SAFE_MATCH_MODE` | `live` | `stub` serves simulated matches and sends nothing (see below). |
| `RESCUEBOX_SAFE_MATCH_DATA_DIR` | `~/.rescuebox/safe-match` (Windows: `%LOCALAPPDATA%\RescueBox\safe-match`) | Holds the upload queue, `outbox.db`, and the unlock token. |
| `RESCUEBOX_SAFE_MATCH_PORT` | `8090` | Port on 127.0.0.1. The SDK reads it too. |
| `RESCUEBOX_SAFE_MATCH_URL`, `RESCUEBOX_SAFE_MATCH_TIMEOUT` | `http://127.0.0.1:8090`, `60` s | Used by the SDK only. |
| `HTTPS_PROXY`, `SSL_CERT_FILE` | none | Agency proxy and certificate authority for reaching UMass. |

`startup/safe_match_start.sh` reads the same variables, except the SDK's, and
passes them to the container. Set them each time you run it. A proxy at `127.0.0.1` on
the host is not reachable from the container; use an address that is.

`RESCUEBOX_SAFE_MATCH_HOST` exists only so the Docker image can listen inside its
container. That container's port is published on the host's loopback interface. Never
expose the service to the network: it has no authentication of its own, except that
unlocking it needs a token. The service writes a new token to `unlock-token` in its data
directory at each start, readable only by the user that runs it, and the unlock command
reads it there. Otherwise, any local user could send the queued essays to a server of
their own.

## Status and troubleshooting

`GET /v1/status` reports the mode, the state of the
connection to UMass, and the number of queued (`pending`) and refused (`failed`) uploads.

| `remote` | Meaning | What to do |
|---|---|---|
| `ok` | UMass accepted the last call, or the check after unlocking. | Nothing. |
| `unchecked` | No call has finished yet. | Check again in a few seconds. |
| `locked` | No credentials since the last start. Uploads are queued. | Unlock it as above. |
| `unauthorized` | UMass rejected the credentials. | New credentials need a UMass redeploy; otherwise ask UMass. |
| `forbidden` | The credentials lack the upload or query permission. | Ask UMass to reissue them. |
| `unavailable` | UMass could not be reached or failed. | Uploads stay queued and resume on their own; check the proxy settings. |

When unlocked, and then every minute until a call succeeds, the service checks the
credentials by sending UMass an empty query, which contains no data.

While UMass is unavailable or rejects the credentials, uploads stay queued, and the
service retries with backoff of up to five minutes. `failed` counts uploads that UMass
refused as invalid. Uploading the same file again replaces them. Logs
(`docker logs rb-safe-match`) record events, statuses and error codes only, never
essays, emails, hashes, file names or tokens.

## Stub mode

With `RESCUEBOX_SAFE_MATCH_MODE=stub`, an in-process imitation of UMass stands in for
the real service. It ranks essays by shared words, keeps everything in memory, and
forgets it on restart. Nothing leaves the machine. Use it to develop and demonstrate
features that use Safe Match without credentials.

## Local API

Requests and responses are JSON. Requests must send `Content-Type: application/json`
and address `127.0.0.1` or `localhost`, which keeps web pages from using the service.

| Endpoint | Body | Response |
|---|---|---|
| `POST /v1/upload` | `sha256`, `investigator_email`, `essay_version`, `essay`, optional `file_name` | `202 {sha256, essay_version, delivery: "queued"}` once the upload is stored. |
| `POST /v1/query` | `essay`, optional `top_k` (1–1000, default 10) | `200 {model, matches: [{sha256, distance, essay_version, investigators}]}`, closest first. |
| `GET /v1/status` | none | See above. |
| `POST /v1/unlock` | the credentials JSON, with the header `X-Unlock-Token` | The status. Used by the unlock command. |

Fields are validated exactly as UMass validates them.

**Errors** have the form `{"error": {"code", "message", "details": {"fields"}}}`, and
messages never repeat submitted values:

| Code | Status | Meaning |
|---|---|---|
| `invalid_json` | 400 | The body is not valid JSON or contains invalid Unicode. |
| `invalid_request` | 400 | A field is wrong. |
| `unsupported_media_type` | 415 | The body is not declared as JSON. |
| `payload_too_large` | 413 | The body is too large. |
| `locked` | 503 | A query arrived before the credentials were entered. |
| `invalid_credentials`, `wrong_unlock_token`, `stub_mode` | 400, 403, 409 | The service refused to unlock. |
| `remote_unauthorized`, `remote_forbidden`, `remote_unavailable` | 503 | A query reached UMass and failed. |

A query stores nothing. To share a query's essay as well, upload it after querying; the
upload then goes through the durable queue.

## Behavior worth knowing

- **Merging.** Uploads for the same file and investigator are merged while they wait.
  UMass ends up in the same state as if each had been sent: a newer essay version
  replaces an older one, and a file name is kept when a later upload omits it,
  unless UMass refused that name.
- **Crashes.** An upload interrupted by a crash or restart is sent again. UMass treats
  repeated uploads as one.
- **Credential changes.** Queued uploads go to whichever UMass deployment the current
  credentials name, for example after switching from staging to production.

## Smoke test

`smoketest.py` starts an intermediary, uploads two synthetic essays, waits for their
delivery, and checks that a paraphrase finds its original ahead of the unrelated essay.
It also checks that query responses contain no essays, and that the intermediary's log
contains no essays, emails, hashes, file names or secrets. Then it stops the intermediary and prints `PASS`
(exit status 0) or `FAIL` with the reason. Run it from the repository root in the
RescueBox environment:

```sh
python src/safe-match-intermediary/smoketest.py         # asks for each input
python src/safe-match-intermediary/smoketest.py --yes   # stub mode, native, no questions
python src/safe-match-intermediary/smoketest.py --mode live --runtime docker
```

| Switch | Default | Purpose |
|---|---|---|
| `--mode` | `stub` | `stub` simulates UMass, so nothing leaves the machine; `live` uses the UMass API. |
| `--runtime` | `native` | `native` runs `python -m safe_match_intermediary`; `docker` builds this directory's image and runs a container. |
| `--credentials` | asks for them, without showing them | A file to read them from in live mode, for developers with staging credentials. |
| `--yes` | off | Answer every question with its default, including live mode's confirmation. |
| `--timeout` | `600` | Seconds to wait for delivery and for UMass to index the essays. |

Every question comes before anything starts, so the run needs no attention once they
are answered. The script asks for each input not given as a switch (Enter takes the
default in brackets) and checks each answer straight away: the credentials must be
valid, and Docker must be running. In live mode it then names the UMass API it will
send to and asks for confirmation, which `--yes` gives. With a switch for every input,
plus `--yes` in live mode, it asks nothing.

Each run uses a free port, a temporary data directory and, with Docker, a container of
its own (`rb-safe-match-smoketest-<pid>`), so a running deployment is unaffected. The
logs stay in the temporary directory printed at the end, and the Docker image stays as
`rescuebox-safe-match-smoketest`. Live runs reuse fixed synthetic hashes (shared with
semantic-match-api's smoke test) with a new essay version each time, so they do not
grow the UMass corpus. New credentials fail with `unauthorized` until UMass redeploys.

## Development

```sh
poetry install --with safe-match --with dev
poetry run pytest src/safe-match-intermediary/tests src/rb-lib/rb/lib/tests/test_safe_match.py -q
RUN_INTEGRATION=1 RESCUEBOX_SAFE_MATCH_CREDENTIALS=/path/to/staging.json \
  poetry run pytest src/safe-match-intermediary/tests/test_sm_live.py
```

| Module | Role |
|---|---|
| `app.py` | HTTP layer |
| `unlock.py` | The command that enters the credentials |
| `outbox.py` | Durable queue and delivery worker |
| `remote.py` | Tokens, calls to UMass, error classes |
| `schemas.py` | Validation, ported from semantic-match-api `service/match_service/schemas.py`; keep the two in step |
| `stub.py` | The imitation used by stub mode and the tests |

The pinned versions in the `Dockerfile` must match `poetry.lock`.
