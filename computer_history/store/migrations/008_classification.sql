DROP VIEW block_evidence_v;

CREATE TABLE projects_new (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  match_key      TEXT NOT NULL UNIQUE,
  description    TEXT,
  status         TEXT NOT NULL,    -- 'proposed' | 'confirmed' | 'archived'
  merged_into_id INTEGER REFERENCES projects_new (id),
  created_at     TEXT NOT NULL
);

INSERT INTO projects_new (id, name, match_key, status, merged_into_id, created_at)
SELECT id, name,
       lower(trim(replace(replace(replace(replace(replace(replace(replace(
         name, '-', ' '), '_', ' '), '  ', ' '), '  ', ' '), '  ', ' '), '  ', ' '), '  ', ' '))),
       status, merged_into_id, created_at
FROM projects;

CREATE TABLE work_types_new (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  match_key      TEXT NOT NULL UNIQUE,
  definition     TEXT NOT NULL,
  includes       TEXT,
  "not"          TEXT,
  status         TEXT NOT NULL,    -- 'active' | 'archived'
  merged_into_id INTEGER REFERENCES work_types_new (id),
  created_at     TEXT NOT NULL
);

INSERT INTO work_types_new (id, name, match_key, definition, status, created_at)
SELECT id, name,
       lower(trim(replace(replace(replace(replace(replace(replace(replace(
         name, '-', ' '), '_', ' '), '  ', ' '), '  ', ' '), '  ', ' '), '  ', ' '), '  ', ' '))),
       COALESCE(description, ''), status, created_at
FROM work_types;

CREATE TABLE blocks_new (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at   TEXT NOT NULL,
  ended_at     TEXT NOT NULL,
  project_id   INTEGER REFERENCES projects_new (id),
  work_type_id INTEGER REFERENCES work_types_new (id),
  confidence   REAL,
  status       TEXT NOT NULL,      -- 'auto' | 'corrected'
  summary      TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);

INSERT INTO blocks_new
SELECT id, started_at, ended_at, project_id, work_type_id, confidence, status, summary,
       created_at, updated_at
FROM blocks;

CREATE TABLE block_tags_new (
  block_id INTEGER NOT NULL REFERENCES blocks_new (id) ON DELETE CASCADE,
  tag      TEXT NOT NULL,
  PRIMARY KEY (block_id, tag)
);

INSERT INTO block_tags_new SELECT block_id, tag FROM block_tags;

DROP TABLE block_tags;
DROP TABLE blocks;
DROP TABLE work_types;
DROP TABLE projects;

ALTER TABLE projects_new RENAME TO projects;
ALTER TABLE work_types_new RENAME TO work_types;
ALTER TABLE blocks_new RENAME TO blocks;
ALTER TABLE block_tags_new RENAME TO block_tags;

CREATE INDEX blocks_started_at ON blocks (started_at);

CREATE VIEW block_evidence_v AS
SELECT
  b.id AS block_id,
  s.observation_id,
  s.source,
  s.started_at,
  s.ended_at,
  s.app,
  s.domain,
  s.url,
  s.title,
  s.text,
  s.extras
FROM blocks AS b
JOIN signals AS s
  ON s.started_at < b.ended_at
 AND (s.ended_at > b.started_at OR s.started_at = b.started_at);

ALTER TABLE classification_runs ADD COLUMN digest_version INTEGER;
ALTER TABLE classification_runs ADD COLUMN text_budget INTEGER;
ALTER TABLE classification_runs ADD COLUMN labelled_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN afk_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN empty_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN unobserved_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN failed_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN capped_windows INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE classification_runs ADD COLUMN cost REAL NOT NULL DEFAULT 0;

CREATE TABLE classification_windows (
  window_start    TEXT PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES classification_runs (id),
  outcome         TEXT NOT NULL,   -- 'labelled' | 'afk' | 'empty' | 'unobserved' | 'failed' | 'capped'
  missing_sources TEXT,
  attempts        INTEGER NOT NULL,
  project_id      INTEGER REFERENCES projects (id),
  work_type_id    INTEGER REFERENCES work_types (id),
  confidence      REAL,
  summary         TEXT,
  tags            TEXT
);

CREATE TABLE classification_calls (
  id                INTEGER PRIMARY KEY,
  run_id            INTEGER NOT NULL REFERENCES classification_runs (id),
  window_starts     TEXT NOT NULL,
  prompt            TEXT NOT NULL,
  reply             TEXT,
  validation_errors TEXT,
  input_tokens      INTEGER,
  output_tokens     INTEGER,
  cost              REAL,
  latency_ms        INTEGER,
  model             TEXT NOT NULL,
  digest_version    INTEGER NOT NULL,
  created_at        TEXT NOT NULL
);

CREATE INDEX classification_calls_created_at ON classification_calls (created_at);
