"""Postgres access for the spike: one idempotent schema and tiny SQL helpers.

The real P0 replaces ``SCHEMA`` with versioned migrations.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
from sqlalchemy import create_engine, text

from rb.workspace.config import DATABASE_URL

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=10, max_overflow=10)

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS cases (
  id serial PRIMARY KEY,
  case_number text UNIQUE NOT NULL,
  investigators text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS archives (
  id serial PRIMARY KEY,
  label text UNIQUE NOT NULL,
  description text NOT NULL DEFAULT '',
  kind text NOT NULL,                       -- folder | ufdr | derived
  source_path text,
  device_name text,
  status text NOT NULL DEFAULT 'importing', -- importing | ready | failed | deleting
  options jsonb NOT NULL DEFAULT '{}',
  report_meta jsonb NOT NULL DEFAULT '{}',
  parent_archive_id int REFERENCES archives(id) ON DELETE CASCADE,
  transform_key text,
  transform_params jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  ingested_at timestamptz
);

CREATE TABLE IF NOT EXISTS case_archives (
  case_id int REFERENCES cases(id) ON DELETE CASCADE,
  archive_id int REFERENCES archives(id) ON DELETE CASCADE,
  PRIMARY KEY (case_id, archive_id)
);

CREATE TABLE IF NOT EXISTS files (
  sha256 text PRIMARY KEY,
  sha1 text,
  md5 text,
  size bigint,
  ext text,
  media_kind text,                          -- image | audio | video | document | text | other
  width int,
  height int,
  duration_s real,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS archive_files (
  id bigserial PRIMARY KEY,
  archive_id int NOT NULL REFERENCES archives(id) ON DELETE CASCADE,
  sha256 text NOT NULL REFERENCES files(sha256),
  rel_path text NOT NULL,
  device_path text,
  fs_name text,
  size bigint,
  mtime timestamptz,
  deleted_state text,
  report_md5 text,
  UNIQUE (archive_id, rel_path)
);
CREATE INDEX IF NOT EXISTS archive_files_sha ON archive_files(sha256);

-- Feature ledger: done | empty (processed, nothing found) | failed
CREATE TABLE IF NOT EXISTS file_features (
  sha256 text REFERENCES files(sha256) ON DELETE CASCADE,
  feature text,
  status text NOT NULL,
  payload jsonb,
  error text,
  duration_ms int,
  computed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (sha256, feature)
);

CREATE TABLE IF NOT EXISTS feature_stats (
  feature text PRIMARY KEY,
  ewma_s real NOT NULL,
  samples int NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fv_semantic (sha256 text PRIMARY KEY REFERENCES files ON DELETE CASCADE, emb vector(1152));
CREATE TABLE IF NOT EXISTS fv_private  (sha256 text PRIMARY KEY REFERENCES files ON DELETE CASCADE, emb vector(1152));
CREATE TABLE IF NOT EXISTS fv_clip     (sha256 text PRIMARY KEY REFERENCES files ON DELETE CASCADE, emb vector(512));
CREATE TABLE IF NOT EXISTS fv_essay    (sha256 text PRIMARY KEY REFERENCES files ON DELETE CASCADE, emb vector(1024));
CREATE TABLE IF NOT EXISTS fv_pdq      (sha256 text PRIMARY KEY REFERENCES files ON DELETE CASCADE, bits bit(256), quality int);
CREATE TABLE IF NOT EXISTS face_detections (
  sha256 text REFERENCES files ON DELETE CASCADE, idx int, bbox jsonb, conf real, emb vector(512),
  PRIMARY KEY (sha256, idx)
);
CREATE TABLE IF NOT EXISTS text_chunks (
  sha256 text REFERENCES files ON DELETE CASCADE, idx int, text text, emb vector(1024),
  PRIMARY KEY (sha256, idx)
);

CREATE TABLE IF NOT EXISTS file_lineage (
  derived_archive_id int REFERENCES archives(id) ON DELETE CASCADE,
  derived_sha256 text,
  source_sha256 text,
  transform_key text,
  model text,
  PRIMARY KEY (derived_archive_id, derived_sha256, source_sha256)
);

CREATE TABLE IF NOT EXISTS tags (
  id serial PRIMARY KEY,
  name text UNIQUE NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS file_tags (
  sha256 text REFERENCES files ON DELETE CASCADE,
  tag_id int REFERENCES tags ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (sha256, tag_id)
);

CREATE TABLE IF NOT EXISTS jobs (
  id serial PRIMARY KEY,
  type text NOT NULL,                       -- import | tool | transform | export | delete | prepare
  title text NOT NULL,
  tool_key text,
  scope jsonb,
  params jsonb NOT NULL DEFAULT '{}',
  case_id int,
  status text NOT NULL DEFAULT 'queued',    -- queued | running | succeeded | failed | canceled | interrupted
  cancel_requested bool NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  error text,
  result_summary jsonb
);
CREATE TABLE IF NOT EXISTS job_steps (
  id serial PRIMARY KEY,
  job_id int REFERENCES jobs ON DELETE CASCADE,
  idx int NOT NULL,
  group_label text,
  label text NOT NULL,
  detail text,
  done int NOT NULL DEFAULT 0,
  total int NOT NULL DEFAULT 0,
  eta_s real,
  status text NOT NULL DEFAULT 'pending',   -- pending | running | done | failed | skipped
  started_at timestamptz,
  finished_at timestamptz
);
CREATE TABLE IF NOT EXISTS job_results (
  job_id int REFERENCES jobs ON DELETE CASCADE,
  rank int,
  sha256 text,
  score real,
  signals jsonb,
  payload jsonb,
  PRIMARY KEY (job_id, rank)
);

CREATE TABLE IF NOT EXISTS verdicts (
  case_id int NOT NULL REFERENCES cases ON DELETE CASCADE,
  sha256 text NOT NULL REFERENCES files ON DELETE CASCADE,
  category int,
  note text NOT NULL DEFAULT '',
  reviewer text,
  decided_at timestamptz NOT NULL DEFAULT now(),
  propagated_from text,
  PRIMARY KEY (case_id, sha256)
);
CREATE TABLE IF NOT EXISTS verdict_history (
  id bigserial PRIMARY KEY,
  case_id int, sha256 text, category int, note text, reviewer text, propagated_from text,
  decided_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS review_sessions (
  id serial PRIMARY KEY,
  scope jsonb NOT NULL,
  case_id int REFERENCES cases ON DELETE CASCADE,
  filters jsonb NOT NULL,
  stack bool NOT NULL,
  items jsonb NOT NULL,                     -- [{"sha": rep, "members": [...]}] in review order
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS settings (
  key text PRIMARY KEY,
  value jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Text review: sessions have a mode (image | text); a verdict records what it was decided from;
-- lineage is looked up both ways (generated text → its evidence, evidence → its texts).
ALTER TABLE review_sessions ADD COLUMN IF NOT EXISTS mode text NOT NULL DEFAULT 'image';
ALTER TABLE review_sessions ADD COLUMN IF NOT EXISTS options jsonb NOT NULL DEFAULT '{}';
ALTER TABLE verdicts ADD COLUMN IF NOT EXISTS basis jsonb;
ALTER TABLE verdict_history ADD COLUMN IF NOT EXISTS basis jsonb;
-- Guided workflows: saved progress, and lists of known or reported file hashes.
CREATE TABLE IF NOT EXISTS guides (
  id serial PRIMARY KEY,
  workflow text NOT NULL,
  case_id int NOT NULL REFERENCES cases ON DELETE CASCADE,
  step text NOT NULL,                       -- the step last worked on
  done jsonb NOT NULL DEFAULT '{}',         -- step -> when it was marked done
  state jsonb NOT NULL DEFAULT '{}',        -- choices made in the steps (archives, jobs, tags, notes)
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
-- "Review a seized computer or drive" and "Review a seized phone" became one workflow; keep the progress made in either.
UPDATE guides SET workflow = 'device', step = CASE step WHEN 'transcribe' THEN 'process' ELSE step END,
  done = jsonb_strip_nulls((done - 'transcribe' - 'where') || jsonb_build_object('process', done->'transcribe', 'known', done->'review'))
  WHERE workflow = 'phone';
UPDATE guides SET workflow = 'device', done = done - 'where' WHERE workflow = 'computer';
CREATE TABLE IF NOT EXISTS hash_sets (
  id serial PRIMARY KEY,
  name text UNIQUE NOT NULL,
  purpose text NOT NULL,                    -- known | reported
  case_id int REFERENCES cases ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS hash_set_items (
  set_id int REFERENCES hash_sets ON DELETE CASCADE,
  hash text NOT NULL,                       -- lower-case hex MD5, SHA-1 or SHA-256
  PRIMARY KEY (set_id, hash)
);
CREATE INDEX IF NOT EXISTS hash_set_items_hash ON hash_set_items(hash);
CREATE INDEX IF NOT EXISTS file_lineage_derived ON file_lineage(derived_sha256);
CREATE INDEX IF NOT EXISTS file_lineage_source ON file_lineage(source_sha256);
"""


def init_schema() -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(SCHEMA)


def q(sql: str, **params: Any) -> list[dict[str, Any]]:
    """Run a query and return rows as dicts."""
    with engine.begin() as conn:
        res = conn.execute(text(sql), params)
        if res.returns_rows:
            return [dict(r._mapping) for r in res]
        return []


def q1(sql: str, **params: Any) -> dict[str, Any] | None:
    rows = q(sql, **params)
    return rows[0] if rows else None


def x(sql: str, **params: Any) -> int:
    with engine.begin() as conn:
        return conn.execute(text(sql), params).rowcount


def xmany(sql: str, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        return
    with engine.begin() as conn:
        conn.execute(text(sql), list(rows))


def vec(v: Iterable[float] | np.ndarray) -> str:
    """pgvector text literal."""
    arr = np.asarray(v, dtype=np.float32).ravel()
    return "[" + ",".join(f"{f:.6f}" for f in arr) + "]"


def parse_vec(s: str | None) -> np.ndarray | None:
    if s is None:
        return None
    return np.asarray(json.loads(s), dtype=np.float32)


def jdump(v: Any) -> str:
    return json.dumps(v, default=str)
