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
