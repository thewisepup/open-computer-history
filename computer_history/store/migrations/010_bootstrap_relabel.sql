CREATE TABLE bootstrap_relabel (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  queued_at     TEXT NOT NULL,
  started_at    TEXT,
  through_run   INTEGER REFERENCES classification_runs (id),  -- windows decided by this run or an earlier one are labelled again
  range_start   TEXT,
  range_end     TEXT,
  done_from     TEXT,             -- the windows from here to range_end are done
  finished_at   TEXT
);
