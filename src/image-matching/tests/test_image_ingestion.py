from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from image_matching import archive_store
from image_matching.hashing import hashers
from image_matching.image_ingestion.tasks import (
    _image_paths,
    _ingest,
    _selected_hashes,
    archive_labels,
    delete_archive,
    delete_parameters_cli_parse,
    delete_task_schema,
    ingest_images,
    ingest_parameters_cli_parse,
    ingest_task_schema,
    rename_archive,
    rename_task_schema,
    send_essays,
    send_parameters_cli_parse,
    send_task_schema,
)
from rb.api.database import Archive, ArchiveFile, FileRecord
from rb.api.models import DirectoryInput
from rb.lib.safe_match import SafeMatchError
from sqlmodel import Session, SQLModel, create_engine

TASKS = "image_matching.image_ingestion.tasks"
SEND = {"label": "case", "investigator_email": " x@e.org ", "share_file_names": "no"}
ALL_YES = {"md5": "yes", "pdq": "yes", "semantic": "yes", "essay": "yes"}
INGEST_DEFAULTS = {"label": "case", "description": "", "max_essay_words": 60}
ARCHIVE_TABLES = [FileRecord.__table__, Archive.__table__, ArchiveFile.__table__]


def _sqlite_session() -> Session:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine, tables=ARCHIVE_TABLES)
    return Session(engine)


def _ingest_paths(session: Session, label: str, paths: dict[str, str]) -> Archive:
    archive = archive_store.create_archive(session, label, "")
    for sha256 in set(paths.values()):
        archive_store.find_or_create_file(session, sha256)
    archive_store.link_files(session, archive, paths)
    session.commit()
    return archive


def test_ingest_schema_has_label_description_and_four_hash_options():
    schema = ingest_task_schema()
    assert [i.key for i in schema.inputs] == ["input_dir"]
    assert [p.key for p in schema.parameters] == [
        "label",
        "description",
        "md5",
        "pdq",
        "semantic",
        "essay",
        "max_essay_words",
        "investigator_email",
        "share_file_names",
    ]
    defaults = {p.key: p.value.default for p in schema.parameters}
    assert defaults["max_essay_words"] == 60
    assert defaults["share_file_names"] == "no"


def test_delete_rename_and_send_schemas():
    assert [p.key for p in send_task_schema().parameters] == list(SEND)
    assert [p.key for p in delete_task_schema().parameters] == [
        "label",
        "retain_hashes",
    ]
    assert [p.key for p in rename_task_schema().parameters] == [
        "old_label",
        "new_label",
    ]


def test_image_paths_skips_gif_tiff_and_non_images(tmp_path):
    for name in ["b.PNG", "a.jpg", "c.webp", "anim.gif", "scan.tiff", "notes.txt"]:
        (tmp_path / name).touch()
    names = [path.rsplit("/", 1)[-1] for path in _image_paths(tmp_path)]
    assert names == ["a.jpg", "b.PNG", "c.webp"]


def test_semantic_option_also_selects_private_hash():
    selected = _selected_hashes({**ALL_YES, "essay": "no", "md5": "no"})
    assert selected == ["pdq", "semantic", "private"]


def test_fill_missing_computes_only_missing_hashes():
    record = FileRecord(sha256="a" * 64, md5="existing")
    fake_hashers = {"md5": MagicMock(), "pdq": MagicMock(return_value="pdq-value")}
    with patch.dict(hashers.HASHERS, fake_hashers):
        computed = hashers.fill_missing(record, "img.jpg", ["md5", "pdq"])
    assert computed == 1
    assert record.pdq_hash == "pdq-value"
    fake_hashers["md5"].assert_not_called()


def test_fill_missing_passes_max_words_to_new_essays():
    record = FileRecord(sha256="a" * 64)
    with patch.object(hashers, "create_redacted_essay", return_value="e") as essay:
        hashers.fill_missing(record, "img.jpg", ["essay"], max_essay_words=25)
    essay.assert_called_once_with("img.jpg", max_words=25)
    assert record.essay == "e"


def test_fill_missing_keeps_stored_essay_when_max_words_changes():
    record = FileRecord(sha256="a" * 64, essay="stored essay")
    with patch.object(hashers, "create_redacted_essay") as essay:
        computed = hashers.fill_missing(record, "img.jpg", ["essay"], 25)
    assert computed == 0
    assert record.essay == "stored essay"
    essay.assert_not_called()


def test_ingest_stores_duplicate_content_once_but_links_both_paths():
    store = MagicMock()
    with (
        patch("image_matching.image_ingestion.tasks.archive_store", store),
        patch(
            "image_matching.image_ingestion.tasks.sha256_file", return_value="h" * 64
        ),
        patch("image_matching.image_ingestion.tasks.fill_missing", return_value=1),
    ):
        _ingest(MagicMock(), "case", "", ["a.jpg", "b.jpg"], ["md5"], 60)
    store.find_or_create_file.assert_called_once()
    linked = store.link_files.call_args.args[2]
    assert linked == {"a.jpg": "h" * 64, "b.jpg": "h" * 64}


def test_delete_and_rename_report_missing_label():
    store = MagicMock()
    store.find_archive.return_value = None
    with (
        patch("image_matching.image_ingestion.tasks.archive_store", store),
        patch("image_matching.image_ingestion.tasks.Session"),
    ):
        deleted = delete_archive({}, {"label": "nope", "retain_hashes": "yes"})
        renamed = rename_archive({}, {"old_label": "nope", "new_label": "new"})
    assert deleted.root.title == "Archive not found"
    assert renamed.root.title == "Archive not found"
    store.delete_archive.assert_not_called()
    store.rename_archive.assert_not_called()


def test_ingest_result_has_the_title_that_starts_send_essays(tmp_path):
    with (
        _sqlite_session() as session,
        patch(f"{TASKS}.Session", return_value=session),
    ):
        result = ingest_images(
            {"input_dir": DirectoryInput(path=str(tmp_path))},
            {**INGEST_DEFAULTS, **ALL_YES, "label": " case ", "essay": "no"},
        )
        assert archive_labels() == ["case"]
    assert result.root.title == "Ingestion complete"


def test_send_essays_sends_each_distinct_file_once():
    with _sqlite_session() as session:
        paths = {"d/b.jpg": "a" * 64, "d/a.jpg": "a" * 64, "d/c.jpg": "c" * 64}
        _ingest_paths(session, "case", paths)
        _ingest_paths(session, "other", {"z.jpg": "e" * 64})
        session.get(FileRecord, "a" * 64).essay = "an essay"
        session.get(FileRecord, "e" * 64).essay = "another case"
        session.commit()
        with (
            patch(f"{TASKS}.Session", return_value=session),
            patch(f"{TASKS}.essay_upload.send_essays") as send,
        ):
            send_essays({}, SEND)
    essays = {"a" * 64: ("an essay", "b.jpg")}
    assert send.call_args.args[1:] == (essays, "x@e.org", False)


def test_send_essays_fails_with_the_reason():
    with (
        _sqlite_session() as session,
        patch(f"{TASKS}.Session", return_value=session),
        patch(f"{TASKS}.essay_upload.send_essays") as send,
    ):
        with pytest.raises(HTTPException, match="No archive"):
            send_essays({}, SEND)
        _ingest_paths(session, "case", {"a.jpg": "a" * 64})
        with pytest.raises(HTTPException, match="no essays"):
            send_essays({}, SEND)
        send.assert_not_called()
        session.get(FileRecord, "a" * 64).essay = "an essay"
        session.commit()
        send.side_effect = SafeMatchError("undelivered", "UMass is down")
        with pytest.raises(HTTPException, match="UMass is down"):
            send_essays({}, SEND)


def test_ingest_rejects_existing_label(tmp_path):
    store = MagicMock()
    with (
        patch("image_matching.image_ingestion.tasks.archive_store", store),
        patch("image_matching.image_ingestion.tasks.Session"),
    ):
        result = ingest_images(
            {"input_dir": DirectoryInput(path=str(tmp_path))},
            {**INGEST_DEFAULTS, **ALL_YES},
        )
    assert result.root.title == "Label already in use"
    store.create_archive.assert_not_called()


def test_rename_rejects_existing_new_label():
    store = MagicMock()
    store.find_archive.side_effect = [MagicMock(), MagicMock()]
    with (
        patch("image_matching.image_ingestion.tasks.archive_store", store),
        patch("image_matching.image_ingestion.tasks.Session"),
    ):
        result = rename_archive({}, {"old_label": "a", "new_label": "b"})
    assert result.root.title == "Label already in use"
    store.rename_archive.assert_not_called()


def test_rename_rejects_empty_new_label():
    with patch("image_matching.image_ingestion.tasks.Session") as session:
        result = rename_archive({}, {"old_label": "a", "new_label": " "})
    assert result.root.title == "Label required"
    session.assert_not_called()


def test_archive_labels_lists_sorted_labels():
    with _sqlite_session() as session:
        _ingest_paths(session, "beta", {"b.jpg": "b" * 64})
        _ingest_paths(session, "alpha", {"a.jpg": "a" * 64})
        with patch(
            "image_matching.image_ingestion.tasks.Session", return_value=session
        ):
            assert archive_labels() == ["alpha", "beta"]


def test_rename_to_same_label_succeeds():
    with _sqlite_session() as session:
        _ingest_paths(session, "a", {"x.jpg": "a" * 64})
        with patch(
            "image_matching.image_ingestion.tasks.Session", return_value=session
        ):
            result = rename_archive({}, {"old_label": "a", "new_label": "a"})
    assert result.root.title == "Archive renamed"


def test_delete_without_retain_keeps_hashes_used_by_other_archives():
    shared, only_a = "s" * 64, "a" * 64
    with _sqlite_session() as session:
        archive_a = _ingest_paths(session, "a", {"x.jpg": shared, "y.jpg": only_a})
        _ingest_paths(session, "b", {"z.jpg": shared})
        removed = archive_store.delete_archive(session, archive_a, retain_hashes=False)
        session.commit()
        assert removed == 2
        assert session.get(FileRecord, shared) is not None
        assert session.get(FileRecord, only_a) is None


def test_delete_with_retain_keeps_all_hashes():
    only_a = "a" * 64
    with _sqlite_session() as session:
        archive_a = _ingest_paths(session, "a", {"x.jpg": only_a})
        archive_store.delete_archive(session, archive_a, retain_hashes=True)
        session.commit()
        assert session.get(FileRecord, only_a) is not None
        assert archive_store.find_archive(session, "a") is None


def test_cli_parsers():
    params = ingest_parameters_cli_parse("case|details|yes|no|yes|no|40|x@e.org|no")
    assert params["label"] == "case"
    assert params["pdq"] == "no"
    assert params["max_essay_words"] == 40
    assert params["investigator_email"] == "x@e.org"
    assert send_parameters_cli_parse("case| x@e.org |no") == SEND
    assert delete_parameters_cli_parse("case,no") == {
        "label": "case",
        "retain_hashes": "no",
    }
