"""The result of a guided workflow: a plain-language HTML report for its reader (a judge, a prosecutor, NCMEC, parents).

No images are included. Everything a tool worked out is labeled as a lead, and what a person decided is kept apart from it.
"""

from __future__ import annotations

import re
from datetime import datetime
from html import escape

from rb.workspace import guide_changes, guides, settings, texts
from rb.workspace.db import q
from rb.workspace.exporters import EXPORTERS, Exporter, _case_of, _stamp
from rb.workspace.guided_tools import MATCH

TITLES = {
    "tip": "Summary of a CyberTip received from NCMEC",
    "device": "Report on the seized devices",
    "reported": "Where the reported files were found",
    "victim": "Referral package: files and findings",
    "altered": "What we found about the reported images",
    "sextortion": "Record of the offender's contact, demands and threats",
}
CATEGORIES = {"1": "Relevant", "2": "Needs a second look", "3": "Not relevant"}
KINDS_ONE = {"image": "image", "video": "video", "audio": "recording", "document": "document", "text": "text file", "other": "other file"}
KINDS = {"image": "images", "video": "videos", "audio": "recordings", "document": "documents", "text": "text files", "other": "other files"}
AI_WORDS = {
    "likely fake": "Signs of AI generation or editing",
    "uncertain": "Unclear",
    "weakly real": "Unclear, but no strong signs",
    "likely real": "No signs found",
}


def e(v) -> str:
    return escape(str(v if v is not None else ""))


def p(text: str) -> str:
    return f"<p>{text}</p>"


def day(v) -> str:
    return str(v or "")[:16].replace("T", " ")


def table(head: list[str], rows: list[list]) -> str:
    """Cells are escaped here; pass a list as a cell for one line per entry."""
    if not rows:
        return p("None.")
    cell = lambda c: "<br>".join(e(i) for i in c) if isinstance(c, list) else e(c)  # noqa: E731
    return ("<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{cell(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>")


def places(f: dict) -> list[str]:
    return [f"{c['label']}: {c['device_path'] or c['rel_path']}" for c in f["copies"]]


def dates(f: dict) -> list[str]:
    return [day(c["mtime"]) or "not recorded" for c in f["copies"]]


def deleted(f: dict) -> list[str]:
    """Only a phone extraction records whether a file had been deleted."""
    return ["Not recorded" if not c["deleted_state"] else ("No" if c["deleted_state"] == "Intact" else f"Yes ({c['deleted_state']})")
            for c in f["copies"]]


def file_table(files: list[dict]) -> str:
    return table(["File", "Where it was", "File date", "Deleted from the device", "Note", "MD5"], [
        [f["name"], places(f), dates(f), deleted(f),
         (f["verdict"] or {}).get("note", ""), f["md5"]] for f in files])


WHERE_NOTE = ("The file date is the date saved with the file. Copying or exporting files can change it. “Not recorded” means the evidence "
              "didn't say whether the file had been deleted; phone extractions usually do, and plain folders don't. Apps and phones also "
              "delete files automatically, so a deleted file doesn't prove that someone removed it on purpose.")


def counts(cid: int, archives: list[int] | None) -> str:
    f = guides.facts(cid, archives)
    kinds = ", ".join(f"{n} {(KINDS_ONE if n == 1 else KINDS).get(k, k)}" for k, n in sorted(f["by_kind"].items(), key=lambda kv: -kv[1]))
    rows = [["Different files", f"{f['n_files']} ({kinds})" if kinds else "0"],
            ["Copies of those files in the evidence", f["n_copies"]]]
    if f["n_known_sets"]:
        rows.append(["Match known material", f["n_known"]])
        rows += [[f"   in the list “{n}”", c] for n, c in f["known_by_set"].items()]
    else:
        rows.append(["Match known material", "Not checked: no list of known files was loaded"])
    rows += [[f"Reviewed: {CATEGORIES[k]}", f["categories"][k]] for k in CATEGORIES]
    rows.append(["Not reviewed and not known", f["n_unreviewed"]])
    out = "<h2>Counts</h2>" + table(["", "Files"], rows)
    if f["n_reviewed"] > 1:
        out += p("Near-identical copies of a picture are grouped during review, and the category chosen for the group is given to every copy in it.")
    if f["n_known"]:
        out += p("A file “matches known material” when its digital fingerprint (hash) is identical to one on the list. The list was loaded "
                 "by the investigator. A matching file isn't shown during review unless the reviewer asks, so it may not have been viewed. "
                 "A file that was also reviewed is counted in both rows.")
    return out


def where(cid: int, archives: list[int] | None, title: str = "Relevant files and where they were") -> str:
    return f"<h2>{title}</h2>" + file_table(guides.files(cid, categories=[1], archives=archives)) + p(WHERE_NOTE)


def new_material(cid: int, g: dict) -> str:
    tag = q("SELECT id FROM tags WHERE name = 'New material'")  # the review's key 4
    files = guides.files(cid, categories=[1], tag_id=tag[0]["id"], archives=g["state"].get("evidence")) if tag else []
    return "<h2>New material for a victim-identification specialist</h2>" + (
        p(f"Tagged as possibly new: {len(files)}.") + table(["File", "Where it was", "MD5"], [[f["name"], places(f), f["md5"]] for f in files])
        if files else p("No files were tagged as new material."))


def authorization(g: dict) -> str:
    a = g["state"].get("authorized")
    if not a:
        return "<h2>Authority to view the files</h2>" + p("Not recorded.")
    return "<h2>Authority to view the files</h2>" + p(
        f"{e(a.get('by') or 'The investigator')} confirmed being authorized to view the files on {e(day(a.get('at')))}."
        + (f" Basis given: {e(a['basis'])}." if a.get("basis") else "")
        + (f" Reference: {e(a['ref'])}." if a.get("ref") else ""))


def in_evidence(g: dict, items: list[dict]) -> list[dict]:
    """Without those from files that were taken out of the workflow. They're kept, and count again if the files are put back."""
    ev = guides.evidence(g["case_id"], g["state"].get("evidence"))
    roots = texts.roots([r["sha256"] for r in items if r.get("sha256")])
    return [r for r in items if not r.get("sha256") or r["sha256"] in ev or any(s in ev for s in roots.get(r["sha256"]) or [])]


def passages(g: dict, title: str) -> str:
    picked = in_evidence(g, g["state"].get("passages") or [])
    return f"<h2>{title}</h2>" + p("The investigator chose these passages. RescueBox suggested them by searching for words and similar phrases, "
                                   "so it may have missed others.") + table(
        ["Why it matters", "What was said", "File"], [[h["label"], h["text"], h.get("file", "")] for h in picked])


def conversations(g: dict) -> str:
    title = "Conversations that may involve children"
    if in_evidence(g, g["state"].get("passages") or []):
        return passages(g, title)
    ran = q("SELECT 1 FROM jobs WHERE id = :j AND status = 'succeeded'", j=g["state"].get("signs_job") or 0)
    return f"<h2>{title}</h2>" + p("RescueBox searched the text for warning signs. The investigator didn't choose any passages for this report. The search can miss things."
                                   if ran else "The text on these devices wasn't searched for warning signs.")


def job_rows(jid: int | None) -> list[dict]:
    return q("SELECT * FROM job_results WHERE job_id = :j ORDER BY rank", j=jid) if jid else []


def names(shas: list[str], cid: int) -> dict[str, list[str]]:
    """Where the files are in this case's evidence. Other cases that hold the same file are never named."""
    out: dict[str, list[str]] = {}
    for r in q("SELECT af.sha256, a.label, coalesce(af.device_path, af.rel_path) AS path FROM archive_files af JOIN archives a ON a.id = af.archive_id "
               "WHERE af.sha256 = ANY(:s) AND a.id = ANY(:a) ORDER BY af.id", s=shas, a=guides.originals(cid)):
        out.setdefault(r["sha256"], []).append(f"{r['label']}: {r['path']}")
    return out


def names_elsewhere(shas: list[str], cid: int) -> dict[str, list[str]]:
    """Where the files are in the other cases, for the search across cases only."""
    out: dict[str, list[str]] = {}
    for r in q("SELECT af.sha256, c.case_number, a.label, coalesce(af.device_path, af.rel_path) AS path FROM archive_files af "
               "JOIN archives a ON a.id = af.archive_id LEFT JOIN case_archives ca ON ca.archive_id = a.id LEFT JOIN cases c ON c.id = ca.case_id "
               "WHERE af.sha256 = ANY(:s) AND a.kind <> 'derived' AND NOT (a.id = ANY(:a)) ORDER BY af.id, c.case_number", s=shas, a=guides.originals(cid)):
        case = f"Case {r['case_number']}" if r["case_number"] else "Not in a case"
        out.setdefault(r["sha256"], []).append(f"{case}, {r['label']}: {r['path']}")
    return out


def matches(cid: int, g: dict) -> str:
    rows = job_rows(g["state"].get("match_job"))
    if not g["state"].get("match_job"):
        return "<h2>Matches</h2>" + p("The search hasn't been run.")
    files = {f["sha256"]: f for f in guides.files(cid, shas=[r["sha256"] for r in rows], archives=g["state"].get("evidence"))}
    nm = names([r["payload"]["query"] for r in rows if r["payload"].get("query")], cid)
    yes, unsure, no = [], [], 0
    for r in rows:
        f = files.get(r["sha256"])
        if not f:
            continue
        cat = (f["verdict"] or {}).get("category")
        if cat == 3:
            no += 1
            continue
        pl = r["payload"]
        reported = nm.get(pl.get("query") or "", [f"Hash {pl.get('hash', '')}"])[0].split("/")[-1].split(": ")[-1]
        (yes if cat == 1 else unsure).append([reported, f["name"], pl["how"], places(f), dates(f), deleted(f), f["md5"]])
    head = ["Reported file", "File found", "Kind of match", "Where it was", "File date", "Deleted from the device", "MD5"]
    return ("<h2>Reported files found, confirmed by the investigator</h2>" + table(head, yes)
            + ("<h2>Possible matches nobody has confirmed</h2>" + table(head, unsure) if unsure else "")
            + (p(f"Other suggested matches that the investigator rejected: {no}.") if no else "")
            + p("“Identical copy” means the two files are exactly the same. “Edited or re-saved copy” means the pictures look almost the same "
                "to RescueBox, so a person compared each one listed as confirmed.") + p(WHERE_NOTE))


def referral(cid: int, g: dict) -> str:
    st = g["state"]
    start = st.get("query") or {}
    out = "<h2>Starting picture</h2>" + (p(f"<b>{e(start['name'])}</b> (MD5 {e(start['md5'])}, SHA-1 {e(start['sha1'])})") if start else p("None chosen."))
    tags = q("SELECT id, name FROM tags WHERE id = ANY(:t) ORDER BY name", t=guides.used_tags(st))
    out += "<h2>Tagged files</h2>" + p("RescueBox listed the closest matches, and the investigator chose which files to tag." if tags else "No files were tagged.")
    for t in tags:
        shas = [r["sha256"] for r in q("SELECT sha256 FROM file_tags WHERE tag_id = :t", t=t["id"])]
        nm = {**names_elsewhere(shas, cid), **names(shas, cid)}  # this case's own copy when there is one
        meta = {r["sha256"]: r for r in q("SELECT * FROM files WHERE sha256 = ANY(:s)", s=shas)}
        rows = []
        for sha in shas:
            m = guides.photo_metadata(sha) if meta[sha]["media_kind"] == "image" else {}
            rows.append([nm.get(sha, [""]), m.get("camera", "—"), m.get("taken", "—"), f"{m['lat']}, {m['lon']}" if "lat" in m else "—",
                         meta[sha]["md5"], meta[sha]["sha1"]])
        out += f"<h3>{e(t['name'])} ({len(shas)})</h3>" + table(["Where it was", "Camera", "Date taken", "Location", "MD5", "SHA-1"], rows)
    notes = st.get("findings") or (st.get("series") or {}).get("notes")
    out += "<h2>Findings</h2>" + p(e(notes or "None written.").replace("\n", "<br>"))
    if g["state"].get("faces_job"):
        hits = job_rows(g["state"]["faces_job"])
        hn = names([h["sha256"] for h in hits], cid)
        marks = {r["sha256"]: r["category"] for r in q("SELECT sha256, category FROM verdicts WHERE case_id = :c AND sha256 = ANY(:s)", c=cid, s=[h["sha256"] for h in hits])}
        kept = [h for h in hits if marks.get(h["sha256"]) != 3]
        out += "<h2>Possible matches in everyday photos</h2>" + p("Suggested by RescueBox because of a similar face. These are leads, not proof that it's the same person.") + table(
            ["File", "Why it was suggested", "Investigator's mark"],
            [[hn.get(h["sha256"], [""]), MATCH[h["payload"]["signal"]][1], {1: "Relevant", 2: "Second look"}.get(marks.get(h["sha256"]), "Not marked")] for h in kept])
        if len(kept) < len(hits):
            out += p(f"Left out because the investigator marked them not relevant: {len(hits) - len(kept)}.")
    return out + p("This package lists the files; it doesn't contain them. Your agency makes the submission. Check with NCMEC for its current "
                   "process and what to include.")


def altered(cid: int, g: dict) -> str:
    st = g["state"]
    rows = job_rows(st.get("ai_job"))
    nm = names([r["sha256"] for r in rows], cid)
    short = lambda s: nm.get(s, ["?"])[0].split("/")[-1].split(": ")[-1]  # noqa: E731
    orig = {}
    for r in job_rows(st.get("original_job")):
        orig.setdefault(r["payload"].get("query"), []).append(r)
    out = "<h2>Summary</h2>"
    if not rows:
        out += p("No image has been checked yet.")
    for r in rows:
        pr = r["payload"]["prediction"]
        out += f"<h3>{e(short(r['sha256']))}</h3>" + p(f"<b>{AI_WORDS.get(pr, e(pr))}.</b> " + {
            "likely fake": "The tool found patterns that often appear in AI-generated or edited pictures of faces. It can't tell which of the two it is.",
            "uncertain": "The tool couldn't decide either way.",
            "weakly real": "The tool leaned toward finding no signs, but wasn't sure.",
            "likely real": "The tool found no patterns of AI generation or editing. This doesn't prove that the picture is real.",
        }.get(pr, "") + f" The tool's score for “generated or edited” was {round(100 * r['score'])} out of 100.")
        for o in orig.get(r["sha256"], [])[:3]:  # strongest first
            # the investigator chose which archives to look in, so one outside this case may be named
            found = (names([o["sha256"]], cid) or names_elsewhere([o["sha256"]], cid)).get(o["sha256"], ["in an archive that isn't in a case"])[0]
            out += p(f"A similar picture was found: {e(found)} ({e(o['payload']['how'].lower())}). A person needs to compare the two to say whether one was made from the other.")
    notes = st.get("findings")
    if notes:
        out += "<h2>What the officer concluded</h2>" + p(e(notes).replace("\n", "<br>"))
    return out + "<h2>How sure is this?</h2>" + p(
        "The tool gives a clue, not proof. It was made for pictures of faces and can be wrong in both directions, especially with screenshots and "
        "small or heavily compressed pictures. Don't accuse or clear anyone because of this score alone.")


def record(g: dict) -> str:
    rows = in_evidence(g, g["state"].get("details") or [])
    rows = sorted(rows, key=lambda r: r.get("date") or r.get("file_date") or "")
    by: dict[str, list[str]] = {}
    for r in rows:
        if r["kind"] in ("email", "phone", "account", "link") or r["label"] == "Payment detail":
            by.setdefault(r["label"], [])
            if r["value"] not in by[r["label"]]:
                by[r["label"]].append(r["value"])
    out = "<h2>Accounts, numbers and payment details</h2>" + p(
        "The investigator chose these as belonging to the offender.") + table(["Type", "Details"], [[k, v] for k, v in by.items()])
    out += "<h2>What happened, with dates</h2>" + table(["Date", "What", "Text", "File"], [
        [r.get("date") or f"{day(r.get('file_date'))} (file date)", r["label"], r["context"], r["file"] + (" (transcript)" if r.get("transcript") else "")]
        for r in rows])
    return out + p("Dates are copied as written in the messages. The entries are listed by that text, so check the order if the messages use different "
                   "date formats. Where a message has no date, the date saved with the file is shown, and it may not be when the message was sent.")


def not_updated(g: dict) -> str:
    out = guide_changes.left_out(g)
    return "<h2>Searches that weren't updated</h2>" + "".join(p(e(t)) for t in out) if out else ""


def build(g: dict) -> str:
    cid, wf, st = g["case_id"], g["workflow"], g["state"]
    ev = st.get("evidence")
    body = {
        "tip": lambda: authorization(g) + counts(cid, ev) + where(cid, ev) + new_material(cid, g),
        "device": lambda: counts(cid, ev) + where(cid, ev) + conversations(g) + new_material(cid, g),
        "reported": lambda: matches(cid, g),
        "victim": lambda: referral(cid, g),
        "altered": lambda: altered(cid, g),
        "sextortion": lambda: record(g) + passages(g, "Passages chosen while reading the conversations"),
    }[wf]()
    used = None if ev is None else [*ev, *(st.get("reported") or []), *(st.get("compare") or [])]
    archives = q("SELECT label, source_path, device_name, ingested_at FROM archives WHERE id = ANY(:a) ORDER BY id", a=guides.originals(cid, used))
    who = " · ".join(x for x in (g["investigators"], settings.get("reviewer_name")) if x)
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{e(g['case_number'])}: {TITLES[wf]}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:1000px;margin:32px auto;padding:0 20px;color:#1e293b;line-height:1.5}"
        "h1{margin-bottom:4px}h2{margin-top:32px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #cbd5e1;padding:6px 8px;"
        "font-size:13px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#f1f5f9;overflow-wrap:normal}.m{color:#64748b}</style></head><body>"
        f"<h1>{TITLES[wf]}</h1><p class='m'>Case {e(g['case_number'])}{' · ' + e(who) if who else ''} · {datetime.now():%Y-%m-%d %H:%M}</p>"
        + not_updated(g) + body + "<h2>Evidence used</h2>" + table(["Name in RescueBox", "Device", "Added from", "Added on"], [
            [a["label"], a["device_name"] or "—", a["source_path"], day(a["ingested_at"])] for a in archives])
        + p("<span class='m'>Prepared with RescueBox (spike version). RescueBox only reads the evidence and doesn't change it. Check this report against "
            "the evidence before you rely on it.</span>") + "</body></html>")


def _run(ctx, scope, out_dir, opts):
    g = guides.get(int(opts["guide_id"]))
    case = _case_of(scope)
    if not case or g["case_id"] != case["id"]:
        raise ValueError("This workflow belongs to another case")
    step = ctx.add_step("Write the report", total=1)
    ctx.start(step)
    safe = re.sub(r"[^\w.-]+", "_", case["case_number"])
    out = out_dir / f"{safe}_{g['workflow']}_{_stamp()}.html"
    out.write_text(build(g), encoding="utf-8")
    ctx.finish(step)
    return {"path": str(out), "message": f"Report ready: {out.name}"}


EXPORTERS["guide_report"] = Exporter("guide_report", "Workflow report", "The result of a guided workflow.", ("case",), [], _run, hidden=True)
