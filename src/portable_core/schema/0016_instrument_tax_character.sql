-- How much of an instrument's income is exempt from federal and from state
-- income tax, from a date. ADR 0053 §4, accepted by the owner on 2026-11-30;
-- this schema checked in and accepted on 2026-12-01.
--
-- The after-tax return taxes income at the account's rate in force
-- (ADR 0053 §2). A rate schedule cannot say which income is exempt: a
-- Treasury's interest owes no state tax, a municipal bond's no federal tax,
-- and a Treasury money fund's dividends are partly exempt from state tax, by
-- a share that changes each year. Taxing them at the full rate would be a
-- silently wrong number, so it is declared here:
--
-- * every interest-bearing instrument held in a taxable account must have a
--   declaration in force before its interest is taxed; until then the
--   after-tax return refuses, naming it;
-- * a fund may have one, and then its dividends are exempt in that share. A
--   fund without one is taxed in full, and every after-tax report says so.
--   A fund's capital-gain distributions are taxable whatever it declares.
--
-- Shares, not flags: 0 is fully taxable, 1 fully exempt, and a fund may sit
-- between. Nothing derived reads this table, and replay does not: it is a
-- reference row, read on the day of each taxable event. Declarations are
-- effective-dated and never edited, as classifications are (migration 13):
-- one entered wrongly is corrected on its own date by a row that names it
-- (ADR 0025 decision 5).
--
-- Additive: one new table, no rebuild.

-- @table instrument_tax_character
-- The share of an instrument's income exempt from federal and from state tax,
-- from a date, and where that was read (ADR 0053 §4).
CREATE TABLE IF NOT EXISTS instrument_tax_character (
    tax_character_id  INTEGER PRIMARY KEY,
    instrument_id     INTEGER NOT NULL REFERENCES instrument (instrument_id),
    effective_from    TEXT NOT NULL,
    -- The share of the income exempt from federal income tax, and so from the
    -- net investment income tax: from 0 to 1.
    federal_exempt    TEXT NOT NULL,  -- decimal
    -- The share exempt from state income tax: from 0 to 1.
    state_exempt      TEXT NOT NULL,  -- decimal
    -- Where the owner read it: a prospectus, a 1099-DIV's footnote, "US
    -- Treasury". Required: a declared exemption is only as good as its source.
    source            TEXT NOT NULL CHECK (length(trim(source)) > 0),
    note              TEXT,
    created_at        TEXT NOT NULL,
    -- The declaration of the same instrument and date this one corrects
    -- (ADR 0025). NULL for an original. A corrected row is kept and not read.
    corrects_tax_character_id INTEGER REFERENCES instrument_tax_character (tax_character_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_instrument_tax_character_original
    ON instrument_tax_character (instrument_id, effective_from)
    WHERE corrects_tax_character_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_instrument_tax_character_corrects
    ON instrument_tax_character (corrects_tax_character_id)
    WHERE corrects_tax_character_id IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS trg_instrument_tax_character_correction_same_key
BEFORE INSERT ON instrument_tax_character
WHEN NEW.corrects_tax_character_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM instrument_tax_character o
    WHERE o.tax_character_id = NEW.corrects_tax_character_id
      AND o.instrument_id = NEW.instrument_id
      AND o.effective_from = NEW.effective_from
)
BEGIN
    SELECT RAISE(ABORT, 'a correction names a tax character of the same instrument and date');
END;

CREATE TRIGGER IF NOT EXISTS trg_instrument_tax_character_no_update
BEFORE UPDATE ON instrument_tax_character
BEGIN
    SELECT RAISE(ABORT, 'a tax character is not edited: correct it on its date (--corrects)');
END;

CREATE TRIGGER IF NOT EXISTS trg_instrument_tax_character_no_delete
BEFORE DELETE ON instrument_tax_character
BEGIN
    SELECT RAISE(ABORT, 'a tax character is not deleted: correct it on its date (--corrects)');
END;
