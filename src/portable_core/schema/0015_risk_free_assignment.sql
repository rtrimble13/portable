-- Which series is the portfolio's risk-free rate, from which date. ADR 0051,
-- phase 2, accepted by the owner on 2026-11-30.
--
-- The rate is a total-return index built by `bmk`, typically a T-bill fund
-- held alone with every distribution reinvested, copied into the portfolio
-- by `pt benchmark import` like any index: the same `benchmark` row, the same
-- `benchmark_level` rows, the same restatement log. This table only says
-- which of them is the risk-free rate a Sharpe ratio is computed over, and
-- from when (PORT-GIPS-F05: the rate is named wherever a ratio is shown).
--
-- It is not `portfolio_benchmark`. A benchmark is what the portfolio is
-- measured against; the rate is what holding nothing at risk would have
-- earned. One series may be both, and assigning it as one does not make it
-- the other. There is no default: with no rate assigned over a window, its
-- Sharpe ratio is null with the reason, never computed over 0%.
--
-- Additive: one new table, no rebuild.

-- @table risk_free_assignment
-- The portfolio's risk-free rate from a date: a `benchmark` row whose
-- levels are the rate's total-return index (ADR 0051).
CREATE TABLE IF NOT EXISTS risk_free_assignment (
    id              INTEGER PRIMARY KEY,
    benchmark_id    INTEGER NOT NULL REFERENCES benchmark (benchmark_id),
    -- The first day the rate covers. Its return over that day runs from the
    -- close before, so the series needs a level on or before it.
    effective_from  TEXT NOT NULL UNIQUE,
    -- Why this series, as it is disclosed beside every Sharpe ratio.
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
