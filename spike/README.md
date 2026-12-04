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

## Demo script (≈ 10 minutes with the bundled fixtures)

1. **Cases** → New case `case123`, investigator `mike` → the header chip shows *Case: case123*.
2. **Import** → Folder `src-tauri/demo/image-matching` as `laptop-photos` (MD5, PDQ, Semantic on);
   then UFDR `src-tauri/demo/ufdr-mount/inputs/test.ufdr` as `Pixel 7 seized phone`. Each shows *Submitted* with **View job** (step
   progress lives on the job page) and the header shows *N jobs running*; a notification with *Open case* appears on
   whatever page you are on when it finishes. The UFDR job reports the device name and "report MD5s verified".
3. **Transform** → Describe Images and Transcribe Audio on case123 → derived archives appear nested under
   their parents on the case page. Re-running processes 0 files.
4. **Investigate** → Image Matching on case123 with a Merkel photo (copy one out of the demo folder),
   PDQ + Semantic + Essay + Face → the *Some preparation will run first* dialog lists missing essays/faces per
   archive with estimates → *Run all*. Results are blurred and greyscale; Select all → Tag "Subject A".
   Try Search Text ("two men shaking hands"), Search Images, Find Face Match, Detect Deepfakes, Age & Gender.
5. **Review** → case123 narrowed to tag *Subject A*; filters Unreviewed + Deduplicate by PDQ/semantic hash;
   the funnel shows counts. In the session: `1`/`2`/`3` decide and advance, `←/→` move, `↑/↓` move a row, `PgUp/PgDn` change page, `Space` (or `R`) reveals — these keys never scroll the page,
   `T` tags, `N` notes. Review the *tag* alone (no case) → browse-and-tag only.
6. **Export** → VICS JSON for case123, Reviewed files report, CASE JSON-LD (validates with `case_validate`),
   Semantic hash metadata, Derived archive files → *Submitted*, then the notification's *Open folder*.
7. **Delete** → on the case page, ⋮ → *Delete permanently…* on a transformation (type its label);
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
| Packaging | none | P6 |

## Tests

```bash
source spike/env.sh
(cd src/rb-workspace && $RB_PY -m pytest tests)   # unit tests, no models
(cd spike/ui_tests && $RB_PY -m pytest)           # simulated-user tests; needs the API running with case123 imported
```
