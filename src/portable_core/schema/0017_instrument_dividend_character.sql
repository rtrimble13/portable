-- The share of an instrument's ordinary dividends taxed as qualified, from a
-- date. ADR 0055, accepted by the owner on 2026-12-02.
--
-- The after-tax return taxes a dividend at the qualified-dividend rate or the
-- ordinary rate (ADR 0053 §2). A ledger row may say which (`is_qualified`),
-- but a broker's activity export does not, so an imported dividend says
-- nothing, and the ledger is append-only: the row cannot be given a character
-- later without reversing it. The 1099-DIV reports the character per payer and
-- year (box 1b within box 1a), so it is declared here, per instrument:
--
-- * a ledger row's own `is_qualified`, where it is not null, wins;
-- * otherwise the declaration in force on the dividend's ex-date applies;
-- * otherwise the after-tax return refuses, naming the dividend, as before.
--
-- A share, not a flag: a fund's dividends are often partly qualified. 0 is
-- wholly non-qualified, 1 wholly qualified. It covers cash and reinvested
-- dividends; a fund's capital-gain distributions keep their own term.
--
-- Nothing derived reads this table, and replay does not: it is a reference
-- row, read on the day of each dividend. Declarations are effective-dated and
-- never edited: one entered wrongly is corrected on its own date by a row that
-- names it (ADR 0025 decision 5), as in migration 16.
--
-- Additive: one new table, no rebuild.

-- @table instrument_dividend_character
-- The share of an instrument's ordinary dividends taxed as qualified, from a
-- date, and where that was read (ADR 0055).
CREATE TABLE IF NOT EXISTS instrument_dividend_character (
    dividend_character_id  INTEGER PRIMARY KEY,
    instrument_id          INTEGER NOT NULL REFERENCES instrument (instrument_id),
    -- The first ex-date it covers.
    effective_from         TEXT NOT NULL,
    -- The share of each dividend taxed as qualified: from 0 to 1.
    qualified_share        TEXT NOT NULL,  -- decimal
    -- Where the owner read it: "1099-DIV 2024, box 1b / 1a", or the owner's own
    -- decision, said as such. Required: a character is only as good as its source.
    source                 TEXT NOT NULL CHECK (length(trim(source)) > 0),
    note                   TEXT,
    created_at             TEXT NOT NULL,
    -- The declaration of the same instrument and date this one corrects
    -- (ADR 0025). NULL for an original. A corrected row is kept and not read.
    corrects_dividend_character_id INTEGER
        REFERENCES instrument_dividend_character (dividend_character_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_instrument_dividend_character_original
    ON instrument_dividend_character (instrument_id, effective_from)
    WHERE corrects_dividend_character_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_instrument_dividend_character_corrects
    ON instrument_dividend_character (corrects_dividend_character_id)
    WHERE corrects_dividend_character_id IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS trg_instrument_dividend_character_correction_same_key
BEFORE INSERT ON instrument_dividend_character
WHEN NEW.corrects_dividend_character_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM instrument_dividend_character o
    WHERE o.dividend_character_id = NEW.corrects_dividend_character_id
      AND o.instrument_id = NEW.instrument_id
      AND o.effective_from = NEW.effective_from
)
BEGIN
    SELECT RAISE(ABORT, 'a correction names a dividend character of the same instrument and date');
END;

CREATE TRIGGER IF NOT EXISTS trg_instrument_dividend_character_no_update
BEFORE UPDATE ON instrument_dividend_character
BEGIN
    SELECT RAISE(ABORT, 'a dividend character is not edited: correct it on its date (--corrects)');
END;

CREATE TRIGGER IF NOT EXISTS trg_instrument_dividend_character_no_delete
BEFORE DELETE ON instrument_dividend_character
BEGIN
    SELECT RAISE(ABORT, 'a dividend character is not deleted: correct it on its date (--corrects)');
END;
