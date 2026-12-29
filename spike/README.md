# Investigation Workflow spike

A throwaway, working spike of the **Investigation Workflow Rework** milestone (#141–#147):
Cases → Import → Transform → Investigate → Review → Export, plus Jobs and Settings, on real data.
It is not meant to be merged; the real work happens in P0–P6.

## Run it (macOS, one laptop)

```bash
spike/run_spike.sh     # starts Postgres (rb-postgres), API :8010, UI :8090
open http://localhost:8090
spike/stop_spike.sh
```

* Data: Postgres database `rescuebox_spike` (same `rb-postgres` container, separate from `rescuebox`)
  and files under `~/.rescuebox/spike` (thumbnails, working copies, UFDR extracts, Transform outputs, exports).
* Classic RescueBox can run at the same time (ports 8000/8080).
* Model files: the gitignored `onnx_models/*.onnx` must exist in this checkout (symlink them from your main
  checkout). Whisper base and BGE-M3 download on first use; Ollama needs `qwen3-vl:4b-instruct`
  (essay hashes), `moondream` (Describe Images) and `gemma3:1b` (Summarize).
* To start over: `spike/reset_spike.sh` (asks first; drops `rescuebox_spike` and deletes `~/.rescuebox/spike`).

## Guided workflows

The first screen (`/`) asks *What do you need to do?* and offers six guided workflows, plus **Open workspace** (top right) for a
manual review with every tool (`/workspace`, the numbered sections below). Unfinished workflows are listed under *Pick up
where you left off*; finished ones are under **Completed tasks**, where they can be opened and changed again.

* A workflow is a preset path over the same cases, archives, jobs, tags and verdicts, so *Open in the workspace* shows the
  same work, and a case can have several workflows. Only the progress (step, choices, notes) is stored, in the `guides` table.
* Steps are defined in `frontend/workspace/guides_def.py`, drawn by `pages_guided.py`, and end in an HTML report without
  images (`guide_report.py`). A report names only its own case's archives, except files tagged in a search across cases and archives the investigator chose to look in.
* No plugin was added. New pieces that use what RescueBox already computes: lists of known or reported hashes
  (`hash_sets.py`), matching a set of files against others, listing the
  closest matches to a picture, and finding warning signs in text (`guided_tools.py`), and photo
  details and contact details (`guides.py`).
* **Going back.** Any step can be opened at any time. When a choice changes (files, reported files, the starting picture, tags given
  while finding matches, …), the steps after it lose their checkmark and are gone through again with Next: quick searches run again by
  themselves, slow ones ask first, and what's new is counted and marked *New* in Review. Jumping ahead shows the old results and leads back
  to where to continue. Undoing the change brings the checkmarks back. Until something is run again, the notice also
  has a button that takes back the latest change and names it, such as *Undo adding “Phone”* (`guide_undo.py`); pressing it again goes one change further back. Categories, tags and notes are never dropped. A search that is
  knowingly not run again is named in the report. `guide_changes.py` saves what each step and search was based on; `standing()` in
  `guides_def.py` knows the order of the steps.
* Steps that find files open them in Review (`review_button` in `pages_guided.py`, `POST /review/results`). Review shows why each file is there, next to the
  picture it matched, and offers bulk tagging; **Back to your steps** returns to the step. A tag on a transcript goes to its recording.
* Known files are filtered out of the review but still counted. Automatic results come with a note on what the tool can get wrong.
* Steps say what RescueBox can't do yet: video stills, a phone's messages by person, telling AI-generated from edited,
  reading words in pictures, and searching other computers.
* Confirming authority to view the files locks the later steps of that workflow only. The workspace doesn't check it.

## Standalone macOS app (internal sharing)

`spike/mac/build_mac.sh` builds `spike/mac/dist/RescueBox.app` and `RescueBox-spike.dmg` (Apple Silicon, unsigned).
The app needs no Docker and no terminal. The client and server still run as separate processes, both on the
user's Mac:

* Opening **RescueBox.app** starts the server process and then opens the UI in its own window. Quitting the
  window stops the server. If the client is force-quit, the server stops itself.
* The server runs a bundled PostgreSQL 16 with pgvector 0.6 (the `pgserver` package) only while the app is open.
* Data lives in `~/.rescuebox/app` (database, thumbnails, derived files, exports), separate from the dev spike's
  `~/.rescuebox/spike`. Logs are in `~/.rescuebox/app/logs` (`server.log`, `client.log`).
* Bundled: the plugins' ONNX models (≈ 4 GB). Downloaded on first use (needs internet): Whisper base, BGE-M3
  and the CLIP processor. Install Ollama and pull the models above for essays, Describe Images and Summarize.
* Ports 8015 (API) and 8095 (UI), so the app can run alongside the dev spike.
* **Folder access:** the first time the app reads evidence in Documents, Desktop, Downloads or an external
  drive, macOS asks "RescueBox would like to access files in…". Click *Allow*. Until someone answers, the
  job that triggered it waits (it shows as running with no progress).
* **First launch on another Mac:** the app is unsigned, so macOS blocks a downloaded copy. Open it once with
  right-click → *Open* → *Open*, or run `xattr -dr com.apple.quarantine /Applications/RescueBox.app`.
* Build needs `pyinstaller`, `pywebview` and `pgserver==0.1.4` in the `rescuebox` env and the ONNX models in place.
  To run the same launcher from source: `source spike/env.sh && $RB_PY spike/mac/rescuebox_app.py`.

## Demo script (≈ 10 minutes with the bundled fixtures)

For the guided version, start a workflow on the first screen and point it at the same folders. For the manual version, click
**Open workspace**:

1. **Cases** → New case `case123`, investigator `mike` → the header chip shows *Case: case123*.
2. **Import** → Folder `src-tauri/demo/image-matching` as `laptop-photos` (MD5, PDQ, Semantic on);
   then UFDR `src-tauri/demo/ufdr-mount/inputs/test.ufdr` as `Pixel 7 seized phone`. Each shows *Submitted* with **View job** (step
   progress lives on the job page) and the header shows *N jobs running*; a notification with *Open case* appears on
   whatever page you are on when it finishes. The UFDR job reports the device name and "report MD5s verified".
   **Archives** lists every data archive, in a case or not, with its cases as links and its transformations folded
   under it (*7 transformations ▸*; a search that only matches transformations shows just those, e.g. *2 of 7*).
   Search, or switch on *Not in any case*.
   Its ⋮ menu runs Investigate, Transform or Review (browse) on it, adds it to a case (or a new case), renames it or
   deletes it. *Review (browse)* opens the review straight away (a transformation in Text mode on its kind of text, an
   original archive in the mode last used); *Configure* there changes it.
3. **Transform** → Describe Images and Transcribe Audio on case123 → derived archives appear nested under
   their parents on the case page. Re-running processes 0 files. When a run finishes, **Review** (in the
   notification or on the job page) opens a text review of the new archive(s): case123 narrowed to them, starting
   on the new kind of text, with verdicts counting toward the original images and recordings. Outside a case it
   is a browse-and-tag review.
4. **Investigate** → Image Matching on case123 with a Merkel photo (copy one out of the demo folder),
   PDQ + Semantic + Essay + Face → the *Some preparation will run first* dialog lists missing essays/faces per
   archive with estimates → *Run all*. Results are blurred and greyscale; Select all → Tag "Subject A".
   Try Search Text ("two men shaking hands"), Search Images, Find Face Match, Detect Deepfakes, Age & Gender.
5. **Review** → case123 narrowed to tag *Subject A*; filters Unreviewed + Deduplicate by PDQ/semantic hash;
   the funnel shows counts. In the session: `1`/`2`/`3` decide and advance, `←/→` move, `↑/↓` move a row, `PgUp/PgDn` change page, `Space` (or `R`) reveals — these keys never scroll the page,
   `T` tags, `N` notes. Review the *tag* alone (no case) → browse-and-tag only.
   Then switch **Mode** to *Text* for case123: each item is still the original file, read through its text
   (a text file itself, or the transcript, description, extracted document text or summary made from it); a verdict
   counts toward the original and records what it was decided from ("…from the description (moondream); image not
   viewed"). The reader has tabs per text, `/` find, clickable transcript timestamps, `Tab` next text, `P` play/pause;
   filters Skip empty text, Deduplicate identical text and Contains personal identifiers. In image mode, text,
   documents and recordings show as icons and open in the same reader.
6. **Export** → VICS JSON for case123, Reviewed files report, CASE JSON-LD (validates with `case_validate`),
   Semantic hash metadata, Derived archive files → *Submitted*, then the notification's *Open folder*.
7. **Delete** → on the case page or the Archives page, ⋮ → *Delete permanently…* on a transformation (type its label);
   the source evidence is never touched (only `~/.rescuebox/spike` content is removed).

## Deliberate shortcuts (vs. the issues)

| Area | Spike | Milestone |
|---|---|---|
| Schema | one idempotent `SCHEMA` string | versioned migrations (P0) |
| Jobs | one worker thread; running → *interrupted* on restart | two lanes, resume (P0) |
| Estimates | per-feature moving average + defaults measured on an M4; no per-device stats | P2 ETA model |
| Near-duplicates | in-memory union-find at review time | kNN edges + HNSW (P4) |
| UFDR | members extracted to the cache at import | streaming + capped LRU cache (P1) |
| Frontend | separate NiceGUI app (`frontend/workspace`) on :8090 | replaces the current shell (P1) |
| Guided workflows | word lists and similar phrases for warning signs; HTML report; known-hash lists are exact matches only | not planned yet |
| Packaging | unsigned macOS app (`spike/mac`), bundled Postgres via `pgserver` | P6 |

## Tests

```bash
source spike/env.sh
(cd src/rb-workspace && $RB_PY -m pytest tests)   # unit tests, no models
(cd spike/ui_tests && $RB_PY -m pytest)           # simulated-user tests; needs the API running with case123 imported
```
