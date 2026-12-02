CREATE TABLE signals_projection (
  id      INTEGER PRIMARY KEY CHECK (id = 1),
  version INTEGER NOT NULL
);

INSERT INTO signals_projection (id, version)
SELECT 1, 0 WHERE EXISTS (SELECT 1 FROM signals);
