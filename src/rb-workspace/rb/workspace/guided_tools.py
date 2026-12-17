"""Searches the guided workflows run. They only combine what RescueBox already computes (hashes, embeddings, faces, text
search); no plugin is added. They run as normal tool jobs, with the same preparation, progress and results.

* match_set   : a whole set of images (an archive, a tag) or a list of hashes against other evidence in one pass.
* closest_matches : the images that match one image (or any of a set of tagged images), closest first. Which of them belong
  together is for the investigator to decide.
* find_signs  : passages in chats, documents and transcripts that match one of several signs, by words and by meaning.
"""

from __future__ import annotations

import re

from rb.workspace import features, hash_sets, settings
from rb.workspace.db import q
from rb.workspace.scope import content_path, model_input_path, scope_archives, scope_files
from rb.workspace.tools import TOOLS, Tool

# signal -> (feature it needs, what a match means). Strongest first: a file is reported under its strongest signal.
MATCH = {
    "exact": ("", "Identical copy"),
    "pdq": ("pdq", "Edited or re-saved copy"),
    "face": ("faces", "Possibly the same person"),
    "semantic": ("semantic", "Looks similar"),
}


def tagged_files(tags: list[int], kinds: list[str] | None = None) -> list[dict]:
    """Every file with at least one of these tags, once each."""
    return list({f["sha256"]: f for t in tags for f in scope_files({"kind": "tag", "id": t}, kinds)}.values())


# how a picture matches the one a search started from
CLOSEST = {"exact": "Your picture", "pdq": "Nearly the same picture", "face": "Possibly the same person", "semantic": "Similar place or scene"}
# what the AI check says, in plain words
AI_SIGNS = {
    "likely fake": ("Signs of AI generation or editing", "The tool found patterns that often appear in AI-generated or edited faces. It can't tell which of the two it is."),
    "uncertain": ("Unclear", "The tool couldn't decide either way."),
    "weakly real": ("Unclear, but no strong signs", "The tool leaned toward finding no signs, but wasn't sure."),
    "likely real": ("No signs found", "The tool found no patterns of AI generation or editing. That doesn't prove the picture is real."),
}


def _vector_hits(table: str, key: str, queries: list[str], shas: list[str], min_sim: float):
    """(query, target, similarity) for every pair at or above min_sim."""
    return q(
        f"SELECT a.sha256 AS query, b.sha256 AS target, max(1 - (a.emb <=> b.emb)) AS s FROM {table} a, {table} b "
        "WHERE a.sha256 = ANY(:q) AND b.sha256 = ANY(:t) AND a.sha256 <> b.sha256 GROUP BY 1, 2 HAVING max(1 - (a.emb <=> b.emb)) >= :m",
        q=queries, t=shas, m=min_sim,
    )


def _match_set(ctx, step, scope, p):
    thr = settings.thresholds()
    signals = [s for s in MATCH if s in (p.get("signals") or ["exact", "pdq"])]
    targets = [f["sha256"] for f in scope_files(scope)]
    queries = tagged_files(p["query_tags"]) if p.get("query_tags") else scope_files(p["query_scope"]) if p.get("query_scope") else []
    if p.get("query_shas") is not None:  # only these of them
        queries = [f for f in queries if f["sha256"] in set(p["query_shas"])]
    qshas = [f["sha256"] for f in queries]
    for s in signals:  # the query set may lie outside the scope that was prepared
        if MATCH[s][0]:
            features.compute(MATCH[s][0], queries)
    ctx.start(step, total=len(signals), detail=f"{len(qshas)} against {len(targets)} files")
    found: dict[str, dict] = {}

    def hit(sha: str, signal: str, score: float, query: str | None, **extra) -> None:
        r = found.setdefault(sha, {"signals": {}, "payload": {}})
        if r["signals"].get(signal, -1) >= score:
            return
        r["signals"][signal] = round(float(score), 3)
        if signal == min(r["signals"], key=list(MATCH).index):
            r["payload"] = {"query": query, "signal": signal, "how": MATCH[signal][1], **extra}

    for s in signals:
        if s == "exact":
            # a file isn't a match for itself: it counts when it's also in an archive the query files didn't come from, or is there more than once
            own = {a["id"] for a in scope_archives(p["query_scope"])} if p.get("query_scope") else set()
            apart = {r["sha256"] for r in q("SELECT sha256 FROM archive_files WHERE sha256 = ANY(:s) AND archive_id = ANY(:a) "
                                            "GROUP BY sha256 HAVING count(*) > 1 OR NOT bool_and(archive_id = ANY(:o))",
                                            s=qshas, a=[a["id"] for a in scope_archives(scope)], o=list(own))}
            for sha in apart if not p.get("exclude_query") else ():
                hit(sha, s, 1.0, sha)
            if p.get("hash_set_id"):
                for sha, h in hash_sets.in_set(int(p["hash_set_id"]), targets).items():
                    hit(sha, s, 1.0, None, hash=h)
        elif s == "pdq":
            for r in q(
                "SELECT a.sha256 AS query, b.sha256 AS target, bit_count(a.bits # b.bits) AS d FROM fv_pdq a, fv_pdq b "
                "WHERE a.sha256 = ANY(:q) AND b.sha256 = ANY(:t) AND a.sha256 <> b.sha256 AND a.quality >= :mq AND b.quality >= :mq "
                "AND bit_count(a.bits # b.bits) <= :d",
                q=qshas, t=targets, mq=thr["pdq_min_quality"], d=thr["pdq_max_distance"],
            ):
                hit(r["target"], s, 1 - r["d"] / 256, r["query"])
        elif s == "semantic":
            for r in _vector_hits("fv_semantic", s, qshas, targets, thr["semantic_similar"]):
                hit(r["target"], s, r["s"], r["query"])
        elif s == "face":
            for r in _vector_hits("face_detections", s, qshas, targets, 1 - thr["face_max_distance"]):
                hit(r["target"], s, r["s"], r["query"])
        ctx.advance(step)
    skip = set(qshas) if p.get("exclude_query") else set()
    rows = [{"sha256": sha, "score": r["signals"][r["payload"]["signal"]], **r} for sha, r in found.items() if sha not in skip]
    order = list(MATCH)
    rows.sort(key=lambda r: (order.index(r["payload"]["signal"]), -r["score"]))
    return rows


TOOLS["match_set"] = Tool(
    "match_set", "Match a Set of Images", "Compare a whole set of images, or a list of hashes, with other evidence.", [],
    lambda p: [MATCH[s][0] for s in (p.get("signals") or ["exact", "pdq"]) if s in MATCH and MATCH[s][0]],
    _match_set, section="guided",
)

# ---------------------------------------------------------------------------
# The images closest to a starting picture
# ---------------------------------------------------------------------------
def _links(a: list[str], b: list[str], thr: dict) -> dict[tuple[str, str], dict[str, float]]:
    """Every pair between two sets of images that looks linked: (sha, sha) in order → {signal: similarity}."""
    out: dict[tuple[str, str], dict[str, float]] = {}
    for r in q(
        "SELECT a.sha256 AS a, b.sha256 AS b, bit_count(a.bits # b.bits) AS d FROM fv_pdq a JOIN fv_pdq b ON a.sha256 <> b.sha256 "
        "WHERE a.sha256 = ANY(:a) AND b.sha256 = ANY(:b) AND a.quality >= :mq AND b.quality >= :mq AND bit_count(a.bits # b.bits) <= :d",
        a=a, b=b, mq=thr["pdq_min_quality"], d=thr["pdq_max_distance"],
    ):
        out.setdefault(tuple(sorted((r["a"], r["b"]))), {})["pdq"] = 1 - r["d"] / 256
    for signal, table, floor in (("face", "face_detections", 1 - thr["face_max_distance"]), ("semantic", "fv_semantic", thr["semantic_similar"])):
        for r in _vector_hits(table, signal, a, b, floor):
            out.setdefault(tuple(sorted((r["query"], r["target"]))), {})[signal] = float(r["s"])
    return out


def _closest_first(row: dict) -> tuple:
    """Nearly the same picture first, then what matches in more ways, then the strongest match."""
    s = row["signals"]
    return "exact" in s, "pdq" in s, len(s), sum(s.values()) / len(s) if s else 0.0


def _closest_matches(ctx, step, scope, p):
    """p: query_image (a path) or query_sha (a file in RescueBox), or query_tags (every file with one of these tags)."""
    thr = settings.thresholds()
    found: dict[str, dict[str, float]] = {}
    if p.get("query_tags"):
        shas = [f["sha256"] for f in scope_files(scope, ["image"])]
        own = {f["sha256"] for f in tagged_files(p["query_tags"], ["image"])}
        ctx.start(step, total=1, detail=f"{len(own)} pictures against {len(shas)}")
        for pair, signals in _links(sorted(own), shas, thr).items():
            for sha in set(pair) - own:
                for k, v in signals.items():
                    found.setdefault(sha, {})[k] = max(v, found.get(sha, {}).get(k, 0))
        ctx.advance(step)
    else:
        own = {p["query_sha"]} if p.get("query_sha") else set()
        path = p.get("query_image") or model_input_path(p["query_sha"], "image")
        if not path:
            raise FileNotFoundError("The starting picture isn't available anymore. Choose it again.")
        for r in TOOLS["image_matching"].run(ctx, step, scope, {"query_image": str(path), "signals": ["pdq", "semantic", "face"]}):
            found[r["sha256"]] = r["signals"]
        found |= {s: {"exact": 1.0} for s in own & {f["sha256"] for f in scope_files(scope, ["image"])}}  # to say which cases hold the picture itself
    rows = [{"sha256": s, "score": round(max(sig.values()), 3), "signals": {k: round(v, 3) for k, v in sig.items()}, "payload": {}}
            for s, sig in found.items()]
    return sorted(rows, key=_closest_first, reverse=True)


TOOLS["closest_matches"] = Tool(
    "closest_matches", "Find Closest Matches", "Find the images closest to a picture, or to a set of tagged pictures.", [],
    lambda p: ["pdq", "semantic", "faces"], _closest_matches, section="guided",
)

# ---------------------------------------------------------------------------
# Signs in text
# ---------------------------------------------------------------------------
# key -> (label, word pattern, sentences searched by meaning)
SIGNS: dict[str, tuple[str, str, list[str]]] = {
    "age": ("Asks or states an age", r"\bhow old\b|\bwhat grade\b|\b(?:your|ur) age\b|\basl\b|\bi(?:'|’)?m (?:only )?(?:[89]|1[0-7])\b|\b(?:[89]|1[0-7]) ?(?:years? old|yo|y/o)\b",
            ["How old are you? What grade are you in?"]),
    "images": ("Asks for images", r"\bsend (?:me )?(?:a |an |some |more |another |one more |your )?(?:pics?|photos?|pictures?|vids?|videos?|nudes?|selfies?)\b|\bshow me (?:your|more)\b",
               ["Send me a photo of yourself."]),
    "secrecy": ("Asks for secrecy", r"\b(?:don(?:'|’)?t|do not|dont) tell\b|\bour (?:little )?secret\b|\bkeep (?:this|it) (?:a )?(?:secret|between us)\b|\bdelete (?:this|these|the|our|your) (?:chats?|messages?|texts?|pics?|photos?)\b",
                ["Don't tell your parents, keep this a secret between us."]),
    "meet": ("Arranges to meet", r"\bmeet (?:me|up|you|at)\b|\bpick (?:you|u) up\b|\bcome over\b|\bwhere do (?:you|u) live\b",
             ["Let's meet up in person, I can pick you up."]),
    "threat": ("Makes a threat", r"\bi(?:'|’)?ll (?:send|post|share|leak|show)\b|\bi will (?:send|post|share|leak|show)\b|\bor else\b|\b(?:send|post|share|leak) (?:it|this|these|them|your \w+) to (?:your|all|every)\w*|\bruin your life\b|\bexpose you\b",
               ["I will send your pictures to all your friends and family unless you do what I say."]),
    "payment": ("Asks for payment", r"\bcash ?app\b|\bvenmo\b|\bpaypal\b|\bzelle\b|\bgift ?cards?\b|\bbitcoin\b|\bsteam cards?\b|\bpay me\b|\bsend (?:me )?(?:the )?money\b",
                ["Pay me money or buy a gift card and send me the code."]),
}


def evidence_text(scope: dict) -> list[dict]:
    """Text files that hold someone's words: original text, transcripts and document text (not RescueBox's own image
    descriptions or summaries)."""
    files = scope_files(scope, ["text"])
    generated = {r["sha256"] for r in q(
        "SELECT DISTINCT derived_sha256 AS sha256 FROM file_lineage WHERE transform_key IN ('describe_images', 'summarize_docs') AND derived_sha256 = ANY(:s)",
        s=[f["sha256"] for f in files])}
    return [f for f in files if f["sha256"] not in generated]


def read(sha: str, limit: int = 2_000_000) -> str:
    p = content_path(sha)
    return p.read_text(encoding="utf-8", errors="ignore")[:limit] if p else ""


def line_at(text: str, start: int, end: int, width: int = 240) -> str:
    """The line a match is on, shortened around the match."""
    a = text.rfind("\n", 0, start) + 1
    b = text.find("\n", end)
    b = len(text) if b < 0 else b
    if b - a > width:
        a, b = max(a, start - width // 2), min(b, end + width // 2)
    return " ".join(text[a:b].split())


def word_hits(text: str, key: str, limit: int = 20) -> list[str]:
    lines = (line_at(text, m.start(), m.end()) for m in re.finditer(SIGNS[key][1], text, re.I))
    return list(dict.fromkeys(lines))[:limit]


def _find_signs(ctx, step, scope, p):
    keys = [k for k in (p.get("signs") or list(SIGNS)) if k in SIGNS]
    files = evidence_text(scope)
    shas = [f["sha256"] for f in files]
    ctx.start(step, total=len(files) + len(keys), detail=f"{len(files)} text files")
    hits: dict[str, list[dict]] = {}
    for s in shas:
        text = read(s)
        for k in keys:
            hits.setdefault(s, []).extend({"sign": k, "label": SIGNS[k][0], "text": ln, "by": "words", "score": 1.0} for ln in word_hits(text, k))
        ctx.advance(step)
    floor = float(settings.get("thr.search_text_min"))
    for k in keys:
        for v in features.bge_embed(SIGNS[k][2]) if shas else ():
            for r in q(
                "SELECT DISTINCT ON (sha256) sha256, text, 1 - (emb <=> CAST(:v AS vector)) AS s FROM text_chunks "
                "WHERE sha256 = ANY(:s) ORDER BY sha256, emb <=> CAST(:v AS vector)",
                v=features.vec(v), s=shas,
            ):
                if r["s"] >= floor and not any(h["sign"] == k for h in hits.get(r["sha256"], [])):
                    hits.setdefault(r["sha256"], []).append(
                        {"sign": k, "label": SIGNS[k][0], "text": r["text"][:240], "by": "meaning", "score": round(float(r["s"]), 3)})
        ctx.advance(step)
    rows = []
    for sha, hs in hits.items():
        if hs:
            sig: dict[str, float] = {}
            for h in hs:
                sig[h["label"]] = max(sig.get(h["label"], 0), h["score"])
            rows.append({"sha256": sha, "score": float(len(sig)), "signals": sig, "payload": {"hits": hs, "snippet": hs[0]["text"]}})
    rows.sort(key=lambda r: (-r["score"], -len(r["payload"]["hits"])))
    return rows


TOOLS["find_signs"] = Tool(
    "find_signs", "Find Signs in Text", "Find passages that suggest grooming, threats or demands.", [],
    lambda p: ["text_chunks"], _find_signs, kinds=("text",), section="guided",
)
