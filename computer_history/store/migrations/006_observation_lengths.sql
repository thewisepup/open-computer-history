CREATE TABLE observation_lengths (
  source          TEXT PRIMARY KEY,
  longest_seconds INTEGER           -- whole seconds, at least the longest length; NULL = unknown
);

INSERT INTO observation_lengths (source, longest_seconds)
SELECT source, CASE WHEN COUNT(*) = COUNT(length) THEN MAX(length) END
FROM (
  SELECT source, unixepoch(ended_at) - unixepoch(started_at) + 1 AS length FROM observations
)
GROUP BY source;
