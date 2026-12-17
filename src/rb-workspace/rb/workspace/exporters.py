"""Export: VICS, semantic hash metadata, reviewed-files report, CASE JSON-LD, derived archive."""

from __future__ import annotations

import csv
import html
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rb.workspace import review, settings
from rb.workspace.config import DERIVED_DIR
from rb.workspace.db import q, q1
from rb.workspace.jobs import JobContext, handler
from rb.workspace.scope import content_path, describe, scope_archives, scope_files

CATEGORY = {1: "Relevant", 2: "Second look", 3: "Not relevant"}


@dataclass
class Exporter:
    key: str
    title: str
    summary: str
    scopes: tuple[str, ...]
    options: list[dict]
    run: Callable[[JobContext, dict, Path, dict], dict]
    hidden: bool = False  # run by a guided workflow, not offered on the Export page


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _case_of(scope: dict) -> dict | None:
    return q1("SELECT * FROM cases WHERE id=:c", c=scope["id"]) if scope["kind"] == "case" else None


def _reviewed(scope: dict, only_reviewed: bool) -> list[dict]:
    files = scope_files(scope)
    shas = [f["sha256"] for f in files]
    case = _case_of(scope)
    verdicts = {}
    if case:
        verdicts = {r["sha256"]: r for r in q("SELECT * FROM verdicts WHERE case_id=:c AND sha256 = ANY(:s)", c=case["id"], s=shas)}
    meta = {r["sha256"]: r for r in q("SELECT * FROM files WHERE sha256 = ANY(:s)", s=shas)}
    copies: dict[str, list] = {}
    for r in q(
        "SELECT af.*, a.label FROM archive_files af JOIN archives a ON a.id=af.archive_id WHERE af.sha256 = ANY(:s) ORDER BY af.id", s=shas
    ):
        copies.setdefault(r["sha256"], []).append(r)
    tags: dict[str, list[str]] = {}
    for r in q("SELECT ft.sha256, t.name FROM file_tags ft JOIN tags t ON t.id=ft.tag_id WHERE ft.sha256 = ANY(:s)", s=shas):
        tags.setdefault(r["sha256"], []).append(r["name"])
    pdq = {r["sha256"]: r["h"] for r in q("SELECT sha256, bits::text AS h FROM fv_pdq WHERE sha256 = ANY(:s)", s=shas)}
    out = []
    for s in shas:
        v = verdicts.get(s)
        if only_reviewed and not v:
            continue
        out.append({"sha256": s, "file": meta[s], "verdict": v, "copies": copies.get(s, []), "tags": tags.get(s, []), "pdq": pdq.get(s)})
    return out


def _bits_to_hex(bits: str | None) -> str | None:
    return format(int(bits, 2), "064x") if bits else None


# ---------------------------------------------------------------------------
def _vics(ctx: JobContext, scope: dict, out_dir: Path, opts: dict) -> dict:
    case = _case_of(scope)
    s1 = ctx.add_step(f"Collect {'reviewed ' if opts.get('reviewed_only', True) else ''}files ({len(scope_archives(scope))} data archives)")
    name = f"{case['case_number'] if case else 'export'}_vics.json"
    s2 = ctx.add_step(f"Write VICS JSON {name}")
    ctx.start(s1, total=1)
    rows = _reviewed(scope, opts.get("reviewed_only", True))
    ctx.finish(s1, detail=f"{len(rows)} media item(s)")
    ctx.start(s2, total=len(rows))
    vmap = {int(k): v for k, v in settings.get("vics.map").items()}
    media = []
    media_dir = out_dir / "media"
    for i, r in enumerate(rows, 1):
        f, v = r["file"], r["verdict"]
        files = []
        for j, c in enumerate(r["copies"], 1):
            files.append({
                "MediaFileID": j,
                "FileName": Path(c["rel_path"]).name,
                "FilePath": c["device_path"] or f"{c['label']}/{c['rel_path']}",
                "Written": c["mtime"].isoformat() if c["mtime"] else None,
            })
        item = {
            "MediaID": i,
            "Category": vmap.get(v["category"], 0) if v else 0,
            "MD5": (f["md5"] or "").upper(),
            "SHA1": (f["sha1"] or "").upper(),
            "MediaSize": f["size"],
            "Comments": (v or {}).get("note") or "",
            "Tags": ", ".join(r["tags"]),
            "IsPrecategorized": False,
            "MediaFiles": files,
            "RescueBoxVerdict": CATEGORY.get(v["category"]) if v else None,
        }
        if opts.get("pdq") and r["pdq"]:
            item["PDQ"] = _bits_to_hex(r["pdq"])
        if opts.get("copy_media"):
            src = content_path(r["sha256"])
            if src:
                media_dir.mkdir(parents=True, exist_ok=True)
                dest = media_dir / f"{r['sha256']}{f['ext'] or ''}"
                shutil.copyfile(src, dest)
                item["RelativeFilePath"] = f"media/{dest.name}"
        media.append(item)
        ctx.advance(s2)
    doc = {
        "odata.metadata": "http://github.com/VICSDATAMODEL/ProjectVic/DataModels/2.0.xml/US/$metadata#Cases",
        "value": [{
            "CaseID": str(case["id"]) if case else "",
            "CaseNumber": case["case_number"] if case else describe(scope),
            "Contact": settings.get("reviewer_name"),
            "SourceApplicationName": "RescueBox",
            "SourceApplicationVersion": "3.0.0-spike",
            "Media": media,
        }],
    }
    out = out_dir / name
    out.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
    ctx.finish(s2)
    cats = {}
    for r in rows:
        if r["verdict"]:
            k = CATEGORY[r["verdict"]["category"]]
            cats[k] = cats.get(k, 0) + 1
    n_arch = len({c["archive_id"] for r in rows for c in r["copies"]})
    breakdown = " · ".join(f"{k} {cats[k]}" for k in CATEGORY.values() if k in cats)
    return {"path": str(out), "message": f"Export complete — {name}: {len(media)} media items from {n_arch} data archives. {breakdown}"}


def _semantic_hashes(ctx, scope, out_dir, opts):
    files = scope_files(scope, ["image"])
    shas = [f["sha256"] for f in files]
    s1 = ctx.add_step("Collect hashes", total=len(shas))
    ctx.start(s1)
    get = lambda t: {r["sha256"]: json.loads(r["e"]) for r in q(f"SELECT sha256, emb::text AS e FROM {t} WHERE sha256 = ANY(:s)", s=shas)}  # noqa: E731
    sem = get("fv_semantic") if opts.get("semantic", True) else {}
    priv = get("fv_private")
    essays = {r["sha256"]: r["e"] for r in q("SELECT sha256, payload->>'essay' AS e FROM file_features WHERE feature='essay' AND sha256 = ANY(:s)", s=shas)}
    pdq = {r["sha256"]: r["h"] for r in q("SELECT sha256, bits::text AS h FROM fv_pdq WHERE sha256 = ANY(:s)", s=shas)}
    md5 = {r["sha256"]: r["md5"] for r in q("SELECT sha256, md5 FROM files WHERE sha256 = ANY(:s)", s=shas)}
    records = []
    for s in shas:
        rec = {"sha256": s, "md5": md5.get(s), "pdq": _bits_to_hex(pdq.get(s)), "private_embedding": priv.get(s), "essay": essays.get(s)}
        if opts.get("semantic", True):
            rec["embedding"] = sem.get(s)
        records.append(rec)
        ctx.advance(s1)
    ctx.finish(s1)
    name = f"semantic_hashes_{_stamp()}.json"
    doc = {
        "format_version": 2,
        "model": "google/siglip2-so400m-patch14-384",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "scope": describe(scope),
        "records": records,
    }
    (out_dir / name).write_text(json.dumps(doc), encoding="utf-8")
    return {"path": str(out_dir / name), "message": f"Export complete — {name}: hashes for {len(records)} images (no images included)"}


def _report(ctx, scope, out_dir, opts):
    case = _case_of(scope)
    s1 = ctx.add_step("Collect reviewed files")
    ctx.start(s1, total=1)
    rows = _reviewed(scope, True)
    ctx.finish(s1, detail=f"{len(rows)} file(s)")
    base = f"{case['case_number']}_reviewed_{_stamp()}"
    csv_path, html_path = out_dir / f"{base}.csv", out_dir / f"{base}.html"
    hdr = ["sha256", "md5", "verdict", "note", "reviewer", "decided_at", "decided_from", "tags", "copies"]

    def basis(v: dict) -> str:
        return review.basis_text(v.get("basis"), v.get("propagated_from")) or ""

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(hdr)
        for r in rows:
            v = r["verdict"]
            w.writerow([r["sha256"], r["file"]["md5"], CATEGORY[v["category"]], v["note"], v["reviewer"], v["decided_at"], basis(v),
                        "; ".join(r["tags"]), " | ".join(f"{c['label']} › {c['device_path'] or c['rel_path']}" for c in r["copies"])])
    trs = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(x or ''))}</td>" for x in (
            CATEGORY[r["verdict"]["category"]], r["verdict"]["note"], ", ".join(r["tags"]),
            "<br>".join(f"{c['label']} › {c['device_path'] or c['rel_path']}" for c in r["copies"]), r["sha256"][:16] + "…",
            r["verdict"]["reviewer"], r["verdict"]["decided_at"], basis(r["verdict"]))) + "</tr>"
        for r in rows
    ).replace("&lt;br&gt;", "<br>")
    html_path.write_text(
        f"<html><head><meta charset='utf-8'><title>{case['case_number']} reviewed files</title>"
        "<style>body{font-family:sans-serif}td,th{border:1px solid #ccc;padding:4px;font-size:13px}</style></head><body>"
        f"<h1>Case {html.escape(case['case_number'])} — reviewed files</h1><p>{len(rows)} file(s). Generated {datetime.now():%Y-%m-%d %H:%M}.</p>"
        "<table><tr><th>Verdict</th><th>Note</th><th>Tags</th><th>Copies</th><th>SHA-256</th><th>Reviewer</th><th>Decided</th><th>Decided from</th></tr>"
        f"{trs}</table></body></html>",
        encoding="utf-8",
    )
    return {"path": str(html_path), "message": f"Export complete — {html_path.name} and {csv_path.name}: {len(rows)} reviewed files"}


def _uuid_ids(doc: dict) -> dict:
    """UCO suggests node IDs end in a UUID: append a deterministic uuid5 to every kb: id (and references)."""
    import uuid

    ids = {n["@id"] for n in doc.get("@graph", []) if isinstance(n, dict) and str(n.get("@id", "")).startswith("kb:")}
    mapping = {i: f"{i}-{uuid.uuid5(uuid.NAMESPACE_URL, 'rescuebox:' + i)}" for i in ids}

    def walk(o):
        if isinstance(o, dict):
            return {k: (mapping.get(v, v) if k == "@id" and isinstance(v, str) else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    return walk(doc)


def _case_jsonld(ctx, scope, out_dir, opts):
    from case_uco import CASEGraph
    from case_uco.case.investigation import Investigation, InvestigativeAction, ProvenanceRecord
    from case_uco.uco.core import Assertion, Relationship
    from case_uco.uco.observable import ContentDataFacet, File, FileFacet
    from case_uco.uco.tool import AnalyticTool, Tool
    from case_uco.uco.types import Hash

    case = _case_of(scope)
    archives = scope_archives(scope)
    jobs = q("SELECT * FROM jobs WHERE case_id = :c AND status = 'succeeded' ORDER BY id", c=case["id"])
    import_jobs = q(
        "SELECT * FROM jobs WHERE type = 'import' AND status='succeeded' AND (params->>'archive_id')::int = ANY(:a) ORDER BY id",
        a=[a["id"] for a in archives],
    )
    s1 = ctx.add_step("Collect provenance", total=1)
    s2 = ctx.add_step("Write CASE JSON-LD")
    ctx.start(s1)
    graph = CASEGraph(kb_prefix="http://rescuebox.org/kb/", extra_context={"rb": "http://rescuebox.org/ns/"})
    rb_tool = graph.create(Tool, id="kb:tool-rescuebox", name="RescueBox", version="3.0.0-spike")
    file_nodes: dict[str, object] = {}

    def file_node(sha: str):
        if sha in file_nodes:
            return file_nodes[sha]
        f = q1("SELECT * FROM files WHERE sha256=:s", s=sha)
        cps = q("SELECT af.rel_path, af.device_path, a.label FROM archive_files af JOIN archives a ON a.id=af.archive_id WHERE af.sha256=:s", s=sha)
        hashes = [Hash(hash_method=["SHA256"], hash_value=sha)]
        if f and f["sha1"]:
            hashes.append(Hash(hash_method=["SHA1"], hash_value=f["sha1"]))
        if f and f["md5"]:
            hashes.append(Hash(hash_method=["MD5"], hash_value=f["md5"]))
        facets = [
            FileFacet(file_path=[c["device_path"] or f"{c['label']}/{c['rel_path']}" for c in cps],
                      file_name=[Path(cps[0]["rel_path"]).name] if cps else [], is_directory=[False]),
            ContentDataFacet(hash=hashes),
        ]
        node = graph.create(File, id=f"kb:file-{sha}", has_facet=facets)
        file_nodes[sha] = node
        return node

    actions = []
    for a in archives:
        ij = next((j for j in import_jobs if (j["params"] or {}).get("archive_id") == a["id"]), None)
        n_files = q1("SELECT count(*) AS n FROM archive_files WHERE archive_id=:a", a=a["id"])["n"]  # type: ignore[index]
        desc = [f"Acquired {a['kind']} '{a['label']}' from {a['source_path'] or 'derived content'}; {n_files} file(s)."]
        if a["device_name"]:
            desc.append(f"Device: {a['device_name']}")
        if a["kind"] == "derived":
            parent = q1("SELECT label FROM archives WHERE id=:p", p=a["parent_archive_id"])
            desc.append(f"Derived by {a['transform_key']} ({(a['transform_params'] or {}).get('model')}) from '{parent['label'] if parent else '?'}'")
        tool = graph.create(AnalyticTool, id=f"kb:tool-{a['kind']}-{a['id']}", name=a["transform_key"] or f"RescueBox import ({a['kind']})")
        act = graph.create(
            InvestigativeAction, id=f"kb:action-archive-{a['id']}", name=f"Import data archive '{a['label']}'",
            description=desc, performer=rb_tool, instrument=[tool],
            start_time=ij["started_at"] if ij else None, end_time=ij["finished_at"] if ij else None,
        )
        actions.append(act)
    for d in archives:
        if d["kind"] != "derived":
            continue
        for r in q("SELECT * FROM file_lineage WHERE derived_archive_id=:d", d=d["id"]):
            actions.append(graph.create(
                Relationship, id=f"kb:rel-derived-{r['derived_sha256'][:16]}-{r['source_sha256'][:16]}",
                is_directional=True, kind_of_relationship="Derived_From",
                source=[file_node(r["derived_sha256"])], target=file_node(r["source_sha256"]),
            ))
    for j in jobs:
        if j["type"] not in ("tool", "transform", "export", "review_prepare"):
            continue
        results = q("SELECT * FROM job_results WHERE job_id=:j ORDER BY rank", j=j["id"])
        res_nodes = []
        for r in results:
            a_ = graph.create(
                Assertion, id=f"kb:assert-{j['id']}-{r['rank']}",
                statement=[f"Rank {r['rank'] + 1}: score {r['score']:.3f}; signals {json.dumps(r['signals'])}"],
            )
            res_nodes.append(a_)
            graph.create(Relationship, id=f"kb:rel-hit-{j['id']}-{r['rank']}", is_directional=True,
                         kind_of_relationship="SearchResultMatch", source=[a_], target=file_node(r["sha256"]))
        params = dict(j["params"] or {})
        params["thresholds_at_run"] = settings.thresholds()
        tool = graph.create(AnalyticTool, id=f"kb:tool-job-{j['id']}", name=j["tool_key"] or params.get("transform") or j["type"])
        actions.append(graph.create(
            InvestigativeAction, id=f"kb:action-job-{j['id']}", name=j["title"],
            description=[f"Scope: {describe(j['scope']) if j['scope'] else '-'}", f"Parameters: {json.dumps(params, default=str)}",
                         (j["result_summary"] or {}).get("message", "")],
            performer=rb_tool, instrument=[tool], result=res_nodes, start_time=j["started_at"], end_time=j["finished_at"],
        ))
    verdicts = q("SELECT * FROM verdicts WHERE case_id=:c", c=case["id"])
    for v in verdicts:
        a_ = graph.create(
            Assertion, id=f"kb:verdict-{v['sha256'][:24]}",
            statement=[f"Verdict {CATEGORY.get(v['category'])} by {v['reviewer'] or 'unknown'} at {v['decided_at']}"
                       + (f" (propagated from {v['propagated_from'][:12]})" if v["propagated_from"] else "")
                       + (f". {review.basis_text(v.get('basis'))}" if v.get("basis") else "")
                       + (f": {v['note']}" if v["note"] else "")],
        )
        actions.append(a_)
        actions.append(graph.create(
            Relationship, id=f"kb:rel-verdict-{v['sha256'][:24]}", is_directional=True,
            kind_of_relationship="Verdict_About", source=[a_], target=file_node(v["sha256"]),
        ))
    graph.create(
        Investigation, id=f"kb:investigation-{case['id']}", name=case["case_number"],
        description=[f"Investigators: {case['investigators'] or '-'}"], focus=["RescueBox case"], object=actions,
    )
    graph.create(ProvenanceRecord, id=f"kb:prov-{case['id']}", exhibit_number=case["case_number"], object=list(file_nodes.values()))
    ctx.finish(s1, detail=f"{len(actions)} actions/assertions, {len(file_nodes)} files")
    ctx.start(s2, total=1)
    name = f"{case['case_number']}_case_{_stamp()}.jsonld"
    (out_dir / name).write_text(json.dumps(_uuid_ids(json.loads(graph.serialize())), indent=2), encoding="utf-8")
    ctx.finish(s2)
    return {"path": str(out_dir / name), "message": f"Export complete — {name}: {len(archives)} data archives, {len(jobs)} jobs, {len(verdicts)} verdicts"}


def _derived(ctx, scope, out_dir, opts):
    a = q1("SELECT * FROM archives WHERE id=:a", a=scope["id"])
    if not a or a["kind"] != "derived":
        raise ValueError("Choose a derived data archive (a Transform output)")
    rows = q("SELECT rel_path FROM archive_files WHERE archive_id=:a", a=a["id"])
    s = ctx.add_step(f"Copy {a['label']}", total=len(rows))
    ctx.start(s)
    dest_root = out_dir / a["label"].replace("/", "_").replace("›", "-")
    for r in rows:
        src = DERIVED_DIR / str(a["id"]) / r["rel_path"]
        dest = dest_root / r["rel_path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        ctx.advance(s)
    ctx.finish(s)
    return {"path": str(dest_root), "message": f"Export complete — {len(rows)} file(s) written to {dest_root.name}"}


EXPORTERS: dict[str, Exporter] = {
    e.key: e
    for e in [
        Exporter("vics", "Project VIC (VICS) JSON", "For Griffeye, AXIOM and other VICS tools.", ("case",),
                 [{"key": "reviewed_only", "label": "Reviewed files only", "default": True},
                  {"key": "md5sha1", "label": "MD5 + SHA-1 (required by VICS)", "default": True, "locked": True},
                  {"key": "pdq", "label": "PDQ hashes", "default": False},
                  {"key": "copy_media", "label": "Copy media files (off = hashes and metadata only)", "default": False}], _vics),
        Exporter("semantic_hashes", "Semantic hash metadata", "Share semantic, private, PDQ and essay hashes without images.",
                 ("case", "archive", "tag"),
                 [{"key": "semantic", "label": "Include non-private semantic hashes", "default": True}], _semantic_hashes),
        Exporter("reviewed_report", "Reviewed files report", "CSV + readable HTML with verdicts, notes, tags and every copy's path.",
                 ("case",), [], _report),
        Exporter("case_jsonld", "CASE JSON-LD", "Provenance of every archive, job, result and verdict in the case.", ("case",), [], _case_jsonld),
        Exporter("derived", "Derived archive files", "Write a Transform output (e.g. transcripts) to a folder.", ("archive",), [], _derived),
    ]
}


@handler("export")
def run_export(ctx: JobContext) -> dict:
    e = EXPORTERS[ctx.params["exporter"]]
    out_dir = Path(ctx.params.get("out_dir") or settings.get("export_dir")).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    return e.run(ctx, ctx.scope or {}, out_dir, ctx.params.get("options") or {})
