"""Unit tests for spike pieces that need no models (the UFDR fixture and pure helpers)."""

from pathlib import Path

import pytest

from rb.workspace.config import DATA_DIR, managed_path
from rb.workspace.media import media_kind
from rb.workspace.review import _merge
from rb.workspace.ufdr import index_ufdr

REPO = Path(__file__).resolve().parents[3]
UFDR = REPO / "src" / "ufdr-mounter" / "ufdr_mounter" / "testdata" / "test.ufdr"


def test_managed_path_refuses_evidence(tmp_path):
    with pytest.raises(PermissionError):
        managed_path(tmp_path / "evidence.jpg")
    with pytest.raises(PermissionError):
        managed_path(DATA_DIR / ".." / "elsewhere")
    assert managed_path(DATA_DIR / "thumbs" / "ab" / "x.jpg")


def test_ufdr_index_reads_report_without_mounting():
    idx = index_ufdr(UFDR)
    assert idx.device_name == "iPhone of Prof Moriarty"
    by_member = {m.zip_member: m for m in idx.members}
    img = by_member["files/Image/4454825783_dbcb233af5_b.jpg"]
    assert img.device_path.startswith("/another/path/on/the/mobile/phone/")
    assert img.report_md5 == "47ed922e769c9063e4ee2d3d7a3dc6c2"
    assert "files/Licenses.txt" in by_member  # untagged member still counted


def test_media_kinds():
    assert media_kind("a/B.JPG") == "image"
    assert media_kind("x.ogg") == "audio"
    assert media_kind("doc.pdf") == "document"
    assert media_kind("notes.txt") == "text"


def test_merge_unions_transitively(monkeypatch):
    monkeypatch.setattr("rb.workspace.review._rep_order", lambda shas: {s: (0, i) for i, s in enumerate(shas)})
    items = [{"sha": s, "members": [s]} for s in "abcd"]
    out = _merge(items, [(0, 1), (1, 2)])
    assert [sorted(i["members"]) for i in out] == [["a", "b", "c"], ["d"]]


def test_text_helpers_strip_transcript_markup():
    from rb.workspace import texts

    transcript = "Language: en\n\n[    0.0s] Meet me at the\n[    2.5s] bus station.\n"
    assert texts.plain(transcript) == "Meet me at the bus station."
    assert texts.normalized("  Meet ME\n\nat the  bus station. ") == texts.normalized("meet me at the bus station.")
    assert texts.is_empty("Language: en\n\n[    0.0s] \n")
    assert [round(t, 1) for _, _, t in texts.timestamps(transcript)] == [0.0, 2.5]
    # Search Text matches whitespace-collapsed chunks that may start mid-word
    full = "Notes.\nMeet me Friday at the bus\nstation before noon."
    start, end = texts.locate(full, "eet me Friday at the bus station before")
    assert full[start:end].startswith("eet me Friday") and full[start:end].endswith("before")


def test_verdict_basis_in_words():
    from rb.workspace.review import basis_text

    assert basis_text({"via": "Description", "model": "moondream:latest", "source_kind": "image", "source_viewed": False}) == (
        "Decided from the description (moondream); image not viewed")
    assert basis_text({"via": "Transcript", "model": "whisper-base", "source_kind": "audio", "source_viewed": True}) == (
        "Decided from the transcript (whisper-base); audio also played")
    assert basis_text({"via": "image", "source_kind": "image", "source_viewed": False}) == "Decided from the image while it was blurred"
    assert basis_text({"via": "Text", "source_kind": "text", "source_viewed": True}) == "Decided from the text"
    assert basis_text(None) is None
    assert basis_text(None, "0123456789abcdef").startswith("Propagated from the stack representative 0123456789ab")


def test_hash_lists_are_read_from_any_text():
    from rb.workspace import hash_sets

    md5, sha1, sha256 = "A" * 32, "b" * 40, "c" * 64
    assert hash_sets.parse(f'name,md5\nx.jpg,{md5}\n{{"SHA1": "{sha1}"}} {sha256} {md5.lower()}') == [md5.lower(), sha1, sha256]
    assert hash_sets.parse("d" * 33 + " not a hash " + "e" * 31) == []


def test_sign_words_find_the_line_and_skip_ordinary_talk():
    from rb.workspace.guided_tools import word_hits

    chat = "jay: how old are you?\nkid: 13\njay: send me a pic, don't tell your mom\nkid: see you at practice"
    assert word_hits(chat, "age") == ["jay: how old are you?"]
    assert word_hits(chat, "images") == word_hits(chat, "secrecy") == ["jay: send me a pic, don't tell your mom"]
    assert word_hits(chat, "threat") == word_hits(chat, "meet") == []


def test_details_are_found_once_per_message_with_their_date():
    from rb.workspace.guides import find_details

    chat = ("[2026-11-05 19:02] jay: pay me 200 on cash app or i'll send these to all your friends\n"
            "[2026-11-05 19:04] jay: i'm @jay_backup99 or text 413-555-0142\n")
    found = [(d["label"], d["date"]) for d in find_details(chat)]
    assert sorted(found) == [("Account name", "2026-11-05 19:04"), ("Phone number", "2026-11-05 19:04"),
                             ("Request for payment", "2026-11-05 19:02"), ("Threat", "2026-11-05 19:02")]


def test_report_tables_escape_evidence_text():
    from rb.workspace.guide_report import TITLES, table
    from rb.workspace.guides import WORKFLOWS

    assert "<script>" not in table(["File"], [["<script>"], [["<script>", "b"]]])
    assert set(TITLES) == set(WORKFLOWS)


def test_closest_matches_come_first():
    from rb.workspace.guided_tools import _closest_first

    rows = [{"id": i, "signals": s} for i, s in {
        "looks similar": {"semantic": 0.95}, "same person and room": {"semantic": 0.7, "face": 0.6}, "re-saved copy": {"pdq": 0.9},
        "looks less similar": {"semantic": 0.6}}.items()]
    assert [r["id"] for r in sorted(rows, key=_closest_first, reverse=True)] == ["re-saved copy", "same person and room", "looks similar", "looks less similar"]


def test_a_picture_without_faces_is_not_an_error(monkeypatch):
    from rb.workspace import features

    monkeypatch.setitem(features._cache, "faces", lambda *a, **k: (False, []))
    assert features.detect_faces([Path("room.jpg")], 0.7) == {"room.jpg": []}
    monkeypatch.setitem(features._cache, "faces", lambda *a, **k: (False, [ValueError("bad model")]))
    with pytest.raises(RuntimeError, match="bad model"):
        features.detect_faces([Path("room.jpg")], 0.7)


def _guide(drift=None, outdated=None, done=(), report_old=False):
    return {"drift": drift or {}, "outdated": outdated or {}, "done": dict.fromkeys(done, "2026-12-23"), "report_old": report_old}


def test_a_change_reopens_only_the_steps_after_it():
    from frontend.workspace.guides_def import WORKFLOWS, standing, steps_in_words

    wf = WORKFLOWS["victim"]  # query, series, faces, clues, result
    steps = [s.key for s in wf.steps]
    # another picture was chosen in step 1
    now = standing(wf, _guide({k: [["query", "you chose another picture"]] for k in steps}, done=steps))
    assert sorted(now.stale) == [1, 2, 3, 4] and now.first == 1 and now.why == ["you chose another picture"]
    # pictures were tagged in step 2: that step itself isn't reopened
    now = standing(wf, _guide({k: [["tags", "you changed which pictures are tagged"]] for k in steps}, done=steps))
    assert sorted(now.stale) == [2, 3, 4]
    # nothing changed, or only something the report shows
    assert standing(wf, _guide(done=steps)).first is None
    assert standing(wf, _guide(done=steps, report_old=True)).first is None
    # a search that is out of date reopens its own step and the report, and steps never done stay as they are
    now = standing(WORKFLOWS["altered"], _guide(outdated={"original_job": ["you added “x” to the places to look"]}, done=["add", "check", "original"], report_old=True))
    assert sorted(now.stale) == [2, 3] and not now.drift
    assert [steps_in_words(s) for s in ([4], [1, 2], [1, 2, 3])] == ["step 5", "steps 2 and 3", "steps 2 to 4"]


def test_changes_are_said_in_words():
    from rb.workspace.guide_changes import CHOICES, compare

    was = {"evidence": {"1": "Laptop", "2": "Phone"}, "query": "a"}
    say = lambda cur: [p for _, p in compare(was, cur, CHOICES)]  # noqa: E731
    assert say({"evidence": {"2": "Phone, renamed", "1": "Laptop"}, "query": "a", "tags": None}) == []
    assert say({"evidence": {"1": "Laptop", "3": "Tablet", "4": "Drive"}, "query": "a"}) == [
        ("you added “Tablet” and “Drive”", "“Tablet” and “Drive” were added"), ("you removed “Phone”", "“Phone” was removed")]
    assert say({**was, "query": "b"})[0][0] == "you chose another picture"
    # which images to search for follows from the files, so it isn't said twice
    assert [k for k, _ in compare({"evidence": {}, "looking_for": "x"}, {"evidence": {"1": "A"}, "looking_for": "y"}, CHOICES)] == ["evidence"]


def test_undo_names_the_one_change_it_takes_back():
    from rb.workspace.guide_undo import _reloaded, says

    none = {"evidence": {}, "compare": {}, "reported": None}
    say = lambda choice, was, cur, state=None, **change: says(choice, {}, state or {}, {**none, **was}, {**none, **cur}, change)  # noqa: E731
    a, ab = {"1": "Laptop"}, {"1": "Laptop", "2": "Phone"}
    assert say("evidence", {"evidence": a}, {"evidence": ab}) == "adding “Phone”"  # not the laptop, which was there before
    assert say("evidence", {"evidence": ab}, {"evidence": a}) == "removing “Phone”"
    assert say("compare", {"compare": a}, {"compare": ab}) == "adding “Phone” to the places to look"
    assert say("reported", {}, {"reported": {"files": a}}) == "adding “Laptop” to the reported files"
    assert say("reported", {"reported": {"hashes": "x"}}, {"reported": {"hashes": "y"}}) == "replacing the hashes"
    assert say("query", {}, {}, {"query": {"name": "b.jpg"}}) == "choosing “b.jpg”"
    assert say("looking_for", {}, {}, {"query_shas": ["x"]}) == "choosing 1 image to search for"
    assert [say("known", {}, {}, list={"name": "NCMEC", **ids}) for ids in ({"new": 2}, {"new": 2, "old": 1}, {"old": 1})] == [
        "loading the list “NCMEC”", "updating the list “NCMEC”", "removing the list “NCMEC”"]
    # loading the same list again isn't a change: undoing the first load then removes the new copy
    assert _reloaded([{"id": "a"}, {"id": "b", "list": {"new": 1}}], 1, 2) == [{"id": "a"}, {"id": "b", "list": {"new": 2}}]
