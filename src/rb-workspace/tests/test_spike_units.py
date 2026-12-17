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
