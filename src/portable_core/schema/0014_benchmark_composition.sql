-- What a benchmark copied from a `.bmk` index brings with it: its composition
-- at each annual period end, and a log of every level restated. ADR 0050,
-- phase 3, accepted by the owner on 2026-11-29.
--
-- `pt benchmark import FILE.bmk` copies an index's total-return levels into
-- `benchmark_level`, each with the `.bmk` file's inputs hash as its source,
-- so the portfolio file stays self-contained (ADR 0050, answer 8). A custom
-- benchmark's components and weights must be disclosed as of each annual
-- period end (PORT-GIPS-G03). `benchmark_component` cannot hold them: each of
-- its rows names a `.port` instrument or another benchmark, and an index's
-- constituents are neither.
--
-- A level already copied is never changed silently: a later import that finds
-- it different is refused unless restated, and each restated level is logged
-- here with the reason.
--
-- Additive: new tables only, no rebuild.

-- @table benchmark_composition
-- An index benchmark's weights on a date: each annual period end it covers,
-- copied from the `.bmk` it was imported from (PORT-GIPS-G03).
CREATE TABLE IF NOT EXISTS benchmark_composition (
    benchmark_id    INTEGER NOT NULL REFERENCES benchmark (benchmark_id),
    -- The close the weights are read at: the index's last session on or
    -- before the period end.
    as_of           TEXT NOT NULL,
    -- The constituent as the index names it: its ticker.
    constituent     TEXT NOT NULL,
    -- Its share of the index at that close, more than 0 and at most 1.
    weight          TEXT NOT NULL,  -- decimal
    -- 'bmk:<inputs hash>', as the levels it came with.
    source          TEXT NOT NULL,
    PRIMARY KEY (benchmark_id, as_of, constituent)
);

-- @table benchmark_level_restatement
-- A benchmark level a later import changed, with its old and new values and
-- why. Append-only: the record of why a benchmark return moved.
CREATE TABLE IF NOT EXISTS benchmark_level_restatement (
    restatement_id  INTEGER PRIMARY KEY,
    benchmark_id    INTEGER NOT NULL REFERENCES benchmark (benchmark_id),
    level_date      TEXT NOT NULL,
    old_level       TEXT NOT NULL,  -- decimal
    new_level       TEXT NOT NULL,  -- decimal
    old_source      TEXT NOT NULL,
    new_source      TEXT NOT NULL,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_benchmark_level_restatement_no_update
BEFORE UPDATE ON benchmark_level_restatement
BEGIN SELECT RAISE(ABORT, 'a restatement is a record, never edited'); END;

CREATE TRIGGER IF NOT EXISTS trg_benchmark_level_restatement_no_delete
BEFORE DELETE ON benchmark_level_restatement
BEGIN SELECT RAISE(ABORT, 'a restatement is a record, never edited'); END;
