-- A benchmark assignment is corrected on its own date. ADR 0056, accepted by the
-- owner on 2026-12-02.
--
-- One date takes one benchmark: a second assignment on a date already taken is
-- refused, so there was no way to replace a benchmark over the days an
-- assignment covers. As every other effective-dated row since ADR 0025, a row
-- is now replaced on its own date by a row that names it. The replaced row is
-- kept, and is not read: its benchmark leaves every return. The correction is
-- disclosed as a retroactive change, naming what it replaced (PORT-GIPS-G04).
--
-- Assignments were never edited or deleted by `portable`; the triggers now say
-- so, as for the other corrected tables.
--
-- Additive: one nullable column, its indexes and triggers, no rebuild. The
-- table's UNIQUE (effective_from, benchmark_id) stands, so a correction cannot
-- restore, on the same date, a benchmark that date already held.

ALTER TABLE portfolio_benchmark ADD COLUMN corrects_id INTEGER
    REFERENCES portfolio_benchmark (id);

CREATE UNIQUE INDEX IF NOT EXISTS ux_portfolio_benchmark_corrects
    ON portfolio_benchmark (corrects_id)
    WHERE corrects_id IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS trg_portfolio_benchmark_correction_same_date
BEFORE INSERT ON portfolio_benchmark
WHEN NEW.corrects_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM portfolio_benchmark o
    WHERE o.id = NEW.corrects_id AND o.effective_from = NEW.effective_from
)
BEGIN
    SELECT RAISE(ABORT, 'a correction names a benchmark assignment of the same date');
END;

CREATE TRIGGER IF NOT EXISTS trg_portfolio_benchmark_correction_retroactive
BEFORE INSERT ON portfolio_benchmark
WHEN NEW.corrects_id IS NOT NULL AND NEW.change_type <> 'retroactive'
BEGIN
    SELECT RAISE(ABORT, 'a benchmark correction rewrites history: it is retroactive');
END;

CREATE TRIGGER IF NOT EXISTS trg_portfolio_benchmark_no_update
BEFORE UPDATE ON portfolio_benchmark
BEGIN
    SELECT RAISE(ABORT, 'a benchmark assignment is not edited: correct it on its date (--corrects)');
END;

CREATE TRIGGER IF NOT EXISTS trg_portfolio_benchmark_no_delete
BEFORE DELETE ON portfolio_benchmark
BEGIN
    SELECT RAISE(ABORT, 'a benchmark assignment is not deleted: correct it on its date (--corrects)');
END;
