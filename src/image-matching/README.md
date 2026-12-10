# Image Matching Plugin

Finds images that match across investigations, both in this RescueBox's own archives and, through the UMass Safe Matching service, in other agencies' collections. It implements two tasks, each shown as its own tool in the RescueBox UI and served under `/image_matching/...` routes:

- **Ingestion** (UI tool **Image Archive Management**, implemented): hashes a folder of images into the shared PostgreSQL database and manages archives (send essays, delete, rename). Each ingestion creates an **archive** named by a unique investigation label. Each distinct image (by SHA-256) is stored once and reused by every archive that contains it, so re-ingesting known images only computes the hashes they are missing.
- **Query** (UI tool **Image Match**, not yet implemented): will search local archives by hash and compare essays with other agencies' through the UMass Safe Matching service.

The plugin never talks to UMass directly. It calls the separate Safe Match intermediary (`src/safe-match-intermediary`, a local service that holds the agency's credentials) through the client in `rb.lib.safe_match`, and the intermediary calls the UMass Safe Matching API.

```mermaid
flowchart LR
    plugin["Image Matching plugin<br/>ingestion, query"] --> db[("Shared PostgreSQL<br/>files, archives")]
    plugin -- "upload" --> intermediary["Safe Match intermediary<br/>127.0.0.1:8090"]
    intermediary --> umass["UMass Safe Matching API"]
```

The Image Archive Management in-app page is [`image_ingestion/app-info.md`](image_matching/image_ingestion/app-info.md).

## Layout

| Path | Responsibility |
|---|---|
| `image_matching/main.py` | Registers the plugin and its tasks |
| `image_matching/archive_store.py` | Reads and writes the shared `files`, `archives` and `archive_files` tables |
| `image_matching/essay_upload.py` | Queues an archive's essays at the Safe Match intermediary and waits until UMass has them |
| `image_matching/image_ingestion/` | Ingestion task: its four subtasks and its in-app page `app-info.md` (implemented) |
| `image_matching/hashing/` | SHA-256 and MD5 (`hashers.py`, which calls `image-similarity` for PDQ, semantic and private hashes), essay generation (`essay.py`) and PII redaction (`privacy.py`) |
| `image_matching/query/` | Query task, not yet implemented; will search archives by hash, query essays through the intermediary, and have its own `app-info.md` |

## Tasks and subtasks

| Task | Subtask | Route | Purpose |
|---|---|---|---|
| Ingestion | Ingest Images | `/image_matching/ingest_images` | Hash a folder into a new archive |
| Ingestion | Send Essays | `/image_matching/send_essays` | Send an archive's essays to UMass |
| Ingestion | Delete Archive | `/image_matching/delete_archive` | Delete an archive; optionally keep its hashes for faster re-ingestion |
| Ingestion | Rename Archive | `/image_matching/rename_archive` | Change an archive's label |
| Query | Not yet implemented | | Find matches for an image in local archives and at UMass |

`POST /image_matching/archive_labels` (no body) returns the existing archive labels, sorted, as a JSON list. It is not a task in the UI. The RescueBox UI calls it to fill the archive picker on Delete Archive and Rename Archive, and to check labels before a job is submitted: the ingest label must be new, and a rename's new label must be non-empty and unused.

Ingest Images takes a folder of images in common formats (JPEG, PNG, BMP, WebP), a label (defaults to the folder name), a description, four hash options that default to Yes, and **Max essay words** (default 60). SHA-256 is always computed.

| Hash | Computed by |
|---|---|
| SHA-256, MD5 | `hashing/hashers.py` |
| PDQ, semantic, private | `image-similarity` (SigLIP2 and CLIPSeg ONNX models); Semantic also creates the private hash |
| Essay | `hashing/essay.py` (`qwen3-vl:4b-instruct` through Ollama), redacted by `hashing/privacy.py` (Presidio) |

The **essay** is one plain paragraph describing people, then key objects, then the scene, kept to whole sentences within **Max essay words** and 350 characters. The 350-character cap always applies, so values above about 60 words have little effect. Essays are stored once per file; changing Max essay words affects only newly generated essays, and existing essays are not regenerated. To regenerate, delete the archive with Retain hashes No and ingest again. Essays stay in the local database until Send Essays sends them. They are not written to the backend log; use the essay smoke test below to read them.

**Send Essays** takes a label, the investigator's email and whether to share file names (default No). It queues every essay in the archive at the [Safe Match intermediary](../safe-match-intermediary/README.md), then waits until UMass has them all. It fails with a reason if the intermediary is off, if UMass refuses an essay, or if none is accepted for 10 minutes. Running it again is safe: UMass replaces an essay only with a higher `ESSAY_VERSION` (`hashing/essay.py`), which identifies the model, prompt and redaction that wrote it. Raise it when any of those change.

In the RescueBox UI, an ingestion with Essay Yes starts Send Essays as a second job, shown with the first in the Jobs list. A failed Send Essays job has a **Retry** button there. Callers of the API start Send Essays themselves.

## Requirements

- PostgreSQL with pgvector, started by `./run_backend_server`.
- MD5 and PDQ: nothing else; they run on CPU.
- Semantic: the `image-similarity` SigLIP2 and CLIPSeg ONNX models; download them with the commands in [image-similarity installation](../image-similarity/README.md#5-installation).
- Send Essays: a running Safe Match intermediary with UMass credentials, or in stub mode.
- Essay: Ollama. `qwen3-vl:4b-instruct` (about 3 GB, several GB of RAM; a GPU helps) is pulled on first use, and Presidio's spaCy model `en_core_web_lg` (about 600 MB) is installed with this plugin.

## Demo images

`src-tauri/demo/image-matching/` holds three image series (3, 3 and 11 images) from the UMass Rescue [image-series-dataset](https://github.com/UMass-Rescue/image-series-dataset), which groups [Wikimedia Commons](https://commons.wikimedia.org) photographs of political figures into series by event. Each image remains under the license on its Commons file page.

## Try it

Start the backend from the repository root and leave it running:

```bash
./run_backend_server
```

### Smoke test

In a second terminal:

```bash
./src/image-matching/smoke_test.sh
```

It ingests `series_0013_Alexandria_Ocasio-Cortez_2019` with MD5 and PDQ only, then checks that the label appears in `archive_labels`, the duplicate-label error, the empty-new-label error, rename, Send Essays with an unknown label, delete, and the not-found error. Each request is printed as a `curl` command. A passing run ends with `PASS: ingest, archive labels, duplicate label, rename, send unknown label, delete` and exits 0; otherwise it prints `FAIL` and exits nonzero. It deletes its own archive. Set `RESCUEBOX_API` to use a backend other than `http://127.0.0.1:8000`.

To also check essays (needs Ollama and Docker; the first run downloads the essay model):

```bash
ESSAY=1 ./src/image-matching/smoke_test.sh
```

After the steps above, it ingests the same folder with Essay only, prints the three redacted essays straight from the `rb-postgres` database (the `psql` command is printed too), checks there are three, deletes that archive, and ends with `PASS: essays`.

To also send those essays to a simulated UMass, start the intermediary in stub mode first. The test stops if the intermediary is not in stub mode, so nothing leaves the machine:

```bash
RESCUEBOX_SAFE_MATCH_MODE=stub bash startup/safe_match_start.sh
ESSAY=1 SAFE_MATCH=1 ./src/image-matching/smoke_test.sh
docker rm -f rb-safe-match   # when done
```

### UI

In a second terminal run `./run_ui_server`, open http://localhost:8080/chatbot, click **Menu**, then **11. Image Archive Management -> Open**.

| Try | Expected result |
|---|---|
| Ingest `series_0013_Alexandria_Ocasio-Cortez_2019`, label blank, Semantic and Essay No | `Archive 'series_0013_Alexandria_Ocasio-Cortez_2019': 3 files.` |
| The same ingest again | Submit blocked on the form: label already exists (no job created) |
| Ingest `series_0014_Alexandria_Ocasio-Cortez_2019` with Essay Yes | `3 files.`; essays are stored in the `files.essay` column |
| The same folder again with a new label | Finishes quickly; existing hashes are reused |
| Open Rename Archive and type `0013` in **Current investigation label** | The list narrows to `series_0013_Alexandria_Ocasio-Cortez_2019` |
| Pick it, rename to `demo-case` | "Archive renamed" |
| Rename with **New investigation label** blank | Submit blocked on the form: enter a new label |
| Delete `demo-case` (picked from the list) with Retain hashes No | "Archive deleted" (3 files) |

Delete any remaining demo archives when done.

## Unit tests

No running backend, Postgres, Ollama or ONNX models needed:

```bash
poetry run pytest src/image-matching/tests frontend/tests/unit/test_image_archive_validation.py
```
