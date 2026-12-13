"""Repositories: the only place SQL lives (ADR 0002).

Each repository takes a connection, speaks SQL to one part of the schema, and
returns domain objects. There is no ORM, no lazy loading, and no query builder
-- what runs is what is written here.

Two disciplines apply throughout:

* **Decimal conversion is explicit** on the way in and out (ADR 0005). The
  write-side adapter turns a ``Decimal`` into canonical text; the read side
  goes through :mod:`portable_core.persistence.mappers`.
* **Money is never compared or ordered in SQL.** The canonical text form
  preserves trailing zeros, so ``'10.500' < '10.6'`` sorts as text and not as
  money. Ordering by money happens in the service layer, in ``Decimal``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar, Final, cast

from portable_core.clock import SYSTEM_CLOCK, Clock
from portable_core.decimals import to_text
from portable_core.domain.allocation import (
    AllocationPolicy,
    AssetClass,
    Classification,
    ClassShare,
    Target,
)
from portable_core.domain.enums import TransactionType
from portable_core.domain.models import (
    Account,
    BasisAdjustment,
    Benchmark,
    CashFlow,
    CorporateAction,
    DividendCharacter,
    Instrument,
    InstrumentEquivalence,
    Lot,
    LotDesignation,
    LotDisposition,
    Position,
    PositionLeg,
    Price,
    PriceAcceptance,
    RealizedGain,
    ReturnPolicy,
    SnapshotPrice,
    StatementPosition,
    TaxCharacter,
    TaxRateSchedule,
    Transaction,
    ValuationSnapshot,
    WashSale,
)
from portable_core.errors import ValidationError
from portable_core.errors.kinds import (
    E_ACCOUNT_NOT_FOUND,
    E_DUPLICATE_REF,
    E_INSTRUMENT_AMBIGUOUS,
    E_INSTRUMENT_NOT_FOUND,
)
from portable_core.persistence import connection, mappers

__all__ = [
    "AccountRepository",
    "BenchmarkRepository",
    "CorporateActionRepository",
    "DesignationRepository",
    "InstrumentRepository",
    "LotRepository",
    "MetaRepository",
    "PolicyRepository",
    "PositionRepository",
    "PriceRepository",
    "RemovedSnapshots",
    "Repositories",
    "StatementRepository",
    "TransactionRepository",
    "ValuationRepository",
]


def _text(value: Decimal | None) -> str | None:
    return None if value is None else to_text(value)


class _Repository:
    """Common base: holds the connection and the clock, nothing more.

    The clock has no default here. A repository gets its clock from the
    :class:`Repositories` bundle, and one added to the bundle without it should
    fail to construct, not quietly stamp from the wall clock.
    """

    def __init__(self, con: sqlite3.Connection, clock: Clock) -> None:
        self.con = con
        #: What every ``created_at`` and ``updated_at`` this repository writes
        #: is read from (ADR 0035). Never ``datetime.now()`` at a call site.
        self.clock = clock


# ── meta ─────────────────────────────────────────────────────────────────────


class MetaRepository(_Repository):
    """Portfolio identity, as key/value."""

    def get(self, key: str) -> str | None:
        row = self.con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def require(self, key: str) -> str:
        value = self.get(key)
        if value is None:
            raise ValidationError(
                f"portfolio metadata is missing required key {key!r}",
                code="PT-E-PORTFOLIO-CORRUPT",
                remedy="Run `pt validate` for the full list of what is missing.",
                key=key,
            )
        return value

    def set(self, key: str, value: str) -> None:
        self.con.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def all(self) -> dict[str, str]:
        return {
            str(r["key"]): str(r["value"])
            for r in self.con.execute("SELECT key, value FROM meta ORDER BY key")
        }

    def record_change(
        self, key: str, old: str | None, new: str, effective_from: date, reason: str
    ) -> None:
        """Log a redefinition or name change (PORT-GIPS-I17)."""
        self.con.execute(
            "INSERT INTO meta_change_log (key, old_value, new_value, effective_from, "
            "reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (key, old, new, effective_from.isoformat(), reason, self.clock.stamp()),
        )


# ── accounts ─────────────────────────────────────────────────────────────────


class AccountRepository(_Repository):
    _COLUMNS = (
        "account_id, name, account_type, custodian, account_alias, opened_date, "
        "closed_date, status, cash_treatment, default_relief_method, "
        "allows_fractional, sweep_instrument_id, currency, note"
    )

    def add(self, account: Account) -> int:
        stamp = self.clock.stamp()
        cursor = self.con.execute(
            "INSERT INTO account (name, account_type, custodian, account_alias, "
            "opened_date, closed_date, status, cash_treatment, default_relief_method, "
            "allows_fractional, sweep_instrument_id, currency, note, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account.name,
                str(account.account_type),
                account.custodian,
                account.account_alias,
                account.opened_date.isoformat(),
                account.closed_date.isoformat() if account.closed_date else None,
                str(account.status),
                str(account.cash_treatment),
                str(account.default_relief_method),
                int(account.allows_fractional),
                account.sweep_instrument_id,
                account.currency,
                account.note,
                stamp,
                stamp,
            ),
        )
        return int(cursor.lastrowid or 0)

    def get(self, account_id: int) -> Account | None:
        row = self.con.execute(
            f"SELECT {self._COLUMNS} FROM account WHERE account_id = ?",  # noqa: S608 -- column list is a class constant
            (account_id,),
        ).fetchone()
        return None if row is None else mappers.to_account(row)

    def by_name(self, name: str) -> Account | None:
        row = self.con.execute(
            f"SELECT {self._COLUMNS} FROM account WHERE name = ?",  # noqa: S608 -- column list is a class constant
            (name,),
        ).fetchone()
        return None if row is None else mappers.to_account(row)

    def resolve(self, reference: str) -> Account:
        """Resolve an account by name, or by id when the reference is numeric.

        Raises:
            ValidationError: naming the accounts that do exist. An error that
                says "not found" without saying what *is* found makes the user
                run a second command to get anywhere.
        """
        account = self.by_name(reference)
        if account is None and reference.isdigit():
            account = self.get(int(reference))
        if account is None:
            raise ValidationError(
                f"no account named {reference!r}",
                code=E_ACCOUNT_NOT_FOUND,
                remedy="`pt account list` shows the accounts in this portfolio.",
                reference=reference,
                known_accounts=[a.name for a in self.all()],
            )
        return account

    def all(self, *, include_closed: bool = True) -> list[Account]:
        sql = f"SELECT {self._COLUMNS} FROM account"  # noqa: S608 -- interpolates fixed literals only; all values are bound
        if not include_closed:
            sql += " WHERE status = 'open'"
        sql += " ORDER BY name"
        return [mappers.to_account(r) for r in self.con.execute(sql)]

    def close(self, account_id: int, on: date) -> None:
        self.con.execute(
            "UPDATE account SET status = 'closed', closed_date = ?, updated_at = ? "
            "WHERE account_id = ?",
            (on.isoformat(), self.clock.stamp(), account_id),
        )

    #: Columns `update` will write. Interpolated into SQL, so the set is
    #: fixed here rather than taken from the caller -- a column name cannot be
    #: bound as a parameter, so an allow-list is the only real guard.
    _UPDATABLE = frozenset(
        {
            "name",
            "custodian",
            "account_alias",
            "cash_treatment",
            "default_relief_method",
            "allows_fractional",
            "sweep_instrument_id",
            "note",
            "status",
            "closed_date",
        }
    )

    def update(self, account_id: int, **fields: Any) -> None:
        if not fields:
            return
        unknown = sorted(set(fields) - self._UPDATABLE)
        if unknown:
            raise ValidationError(
                f"cannot update account column(s): {', '.join(unknown)}",
                code="PT-E-USAGE",
                remedy=f"Updatable columns are: {', '.join(sorted(self._UPDATABLE))}.",
                unknown=unknown,
            )
        keys = sorted(fields)
        assignments = ", ".join(f"{key} = ?" for key in keys)
        self.con.execute(
            f"UPDATE account SET {assignments}, updated_at = ? "  # noqa: S608 -- keys are allow-listed above
            "WHERE account_id = ?",
            (*(fields[k] for k in keys), self.clock.stamp(), account_id),
        )

    # ── tax rates ────────────────────────────────────────────────────────────

    def add_rate_schedule(self, schedule: TaxRateSchedule) -> int:
        cursor = self.con.execute(
            "INSERT INTO tax_rate_schedule (account_id, effective_from, "
            "short_term_federal, long_term_federal, state, niit, qualified_dividend, "
            "note, created_at, corrects_rate_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                schedule.account_id,
                schedule.effective_from.isoformat(),
                to_text(schedule.short_term_federal),
                to_text(schedule.long_term_federal),
                to_text(schedule.state),
                to_text(schedule.niit),
                _text(schedule.qualified_dividend),
                schedule.note,
                self.clock.stamp(),
                schedule.corrects_rate_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    def rate_schedules(
        self, account_id: int, *, include_corrected: bool = False
    ) -> list[TaxRateSchedule]:
        """The account's schedules by date: the ones in force, unless told otherwise.

        A schedule another one corrects (ADR 0025) is kept, so the history shows
        it, and is never read for a rate.
        """
        current = (
            ""
            if include_corrected
            else " AND NOT EXISTS (SELECT 1 FROM tax_rate_schedule c "
            "WHERE c.corrects_rate_id = t.rate_id)"
        )
        return [
            mappers.to_tax_rate_schedule(r)
            for r in self.con.execute(
                "SELECT * FROM tax_rate_schedule t WHERE account_id = ?"  # noqa: S608 -- appends a fixed clause only; values are bound
                + current
                + " ORDER BY effective_from, rate_id",
                (account_id,),
            )
        ]


# ── instruments ──────────────────────────────────────────────────────────────


class InstrumentRepository(_Repository):
    #: Columns `update` will write: description and identifiers. Interpolated
    #: into SQL, so the set is fixed here, as for accounts. Never the symbol
    #: (ADR 0034), the type, or anything a valuation reads.
    _UPDATABLE = frozenset(
        {
            "name",
            "exchange",
            "cusip",
            "isin",
            "figi",
            "sector",
            "industry",
            "asset_class",
            "country",
        }
    )

    def update(self, instrument_id: int, **fields: Any) -> None:
        if not fields:
            return
        unknown = sorted(set(fields) - self._UPDATABLE)
        if unknown:
            raise ValidationError(
                f"cannot update instrument column(s): {', '.join(unknown)}",
                code="PT-E-USAGE",
                remedy=f"Updatable columns are: {', '.join(sorted(self._UPDATABLE))}.",
                unknown=unknown,
            )
        keys = sorted(fields)
        assignments = ", ".join(f"{key} = ?" for key in keys)
        self.con.execute(
            f"UPDATE instrument SET {assignments}, updated_at = ? "  # noqa: S608 -- keys are allow-listed above
            "WHERE instrument_id = ?",
            (*(fields[k] for k in keys), self.clock.stamp(), instrument_id),
        )

    def holding_identifier(self, column: str, value: str) -> Instrument | None:
        """The instrument whose *column* (cusip, isin or figi) is *value*, if any."""
        if column not in {"cusip", "isin", "figi"}:  # pragma: no cover -- fixed callers
            raise ValueError(column)
        row = self.con.execute(
            f"SELECT * FROM instrument WHERE {column} = ? ORDER BY instrument_id LIMIT 1",  # noqa: S608 -- column is one of three literals
            (value,),
        ).fetchone()
        return None if row is None else self._hydrate(row)

    def set_market_price(self, instrument_id: int, has_market_price: bool) -> None:
        """Say whether anything quotes this instrument (ADR 0028)."""
        self.con.execute(
            "UPDATE instrument SET has_market_price = ?, updated_at = ? "
            "WHERE instrument_id = ?",
            (int(has_market_price), self.clock.stamp(), instrument_id),
        )

    def add(self, instrument: Instrument) -> int:
        stamp = self.clock.stamp()
        cursor = self.con.execute(
            "INSERT INTO instrument (symbol, instrument_type, name, currency, exchange, "
            "cusip, isin, figi, sector, industry, asset_class, country, is_active, "
            "source, provider_ref, has_market_price, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                instrument.symbol,
                str(instrument.instrument_type),
                instrument.name,
                instrument.currency,
                instrument.exchange,
                instrument.cusip,
                instrument.isin,
                instrument.figi,
                instrument.sector,
                instrument.industry,
                instrument.asset_class,
                instrument.country,
                int(instrument.is_active),
                instrument.source,
                instrument.provider_ref,
                int(instrument.has_market_price),
                stamp,
                stamp,
            ),
        )
        instrument_id = int(cursor.lastrowid or 0)

        if instrument.option is not None:
            option = instrument.option
            self.con.execute(
                "INSERT INTO instrument_option (instrument_id, underlier_instrument_id, "
                "option_right, strike, expiry, multiplier, occ_symbol, exercise_style, "
                "settlement) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    instrument_id,
                    option.underlier_instrument_id,
                    str(option.option_right),
                    to_text(option.strike),
                    option.expiry.isoformat(),
                    to_text(option.multiplier),
                    option.occ_symbol,
                    str(option.exercise_style),
                    option.settlement,
                ),
            )
        if instrument.bond is not None:
            bond = instrument.bond
            self.con.execute(
                "INSERT INTO instrument_bond (instrument_id, issuer, coupon_rate, "
                "coupon_frequency, maturity_date, day_count, face_value, "
                "first_coupon_date, quote_basis, is_callable, next_call_date, "
                "next_call_price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    instrument_id,
                    bond.issuer,
                    to_text(bond.coupon_rate),
                    bond.coupon_frequency,
                    bond.maturity_date.isoformat(),
                    str(bond.day_count),
                    to_text(bond.face_value),
                    bond.first_coupon_date.isoformat() if bond.first_coupon_date else None,
                    bond.quote_basis,
                    int(bond.is_callable),
                    bond.next_call_date.isoformat() if bond.next_call_date else None,
                    _text(bond.next_call_price),
                ),
            )

        self.con.execute(
            "INSERT INTO instrument_symbol_history (instrument_id, symbol, valid_from, "
            "is_primary, source) VALUES (?, ?, ?, 1, ?)",
            (instrument_id, instrument.symbol, "1900-01-01", instrument.source),
        )
        return instrument_id

    def get(self, instrument_id: int) -> Instrument | None:
        row = self.con.execute(
            "SELECT * FROM instrument WHERE instrument_id = ?", (instrument_id,)
        ).fetchone()
        if row is None:
            return None
        return self._hydrate(row)

    def _hydrate(self, row: sqlite3.Row) -> Instrument:
        instrument_id = int(row["instrument_id"])
        option_row = self.con.execute(
            "SELECT * FROM instrument_option WHERE instrument_id = ?", (instrument_id,)
        ).fetchone()
        bond_row = self.con.execute(
            "SELECT * FROM instrument_bond WHERE instrument_id = ?", (instrument_id,)
        ).fetchone()
        return mappers.to_instrument(row, option_row, bond_row)

    def find(self, symbol: str, *, on: date | None = None) -> Instrument | None:
        """:meth:`resolve`, but absence is an answer rather than an error.

        For a caller whose job is to *report* what does not match -- `pt
        reconcile` names an identifier it cannot place rather than abandoning
        the whole comparison over one line.

        Ambiguity still raises: two instruments answering to one identifier is
        a question only a person can settle, and picking either would put a
        quantity against the wrong security.
        """
        return self._resolve(symbol, on=on, required=False)

    def resolve(self, symbol: str, *, on: date | None = None) -> Instrument:
        """Resolve a symbol to an instrument, as of a date.

        Resolution order, documented in `docs/domain-model.md`: internal id,
        then CUSIP/ISIN/FIGI, then the symbol **as it stood on the relevant
        date**. Resolving by today's symbol would silently rewrite history
        whenever a ticker has been reassigned.
        """
        found = self._resolve(symbol, on=on, required=True)
        assert found is not None
        return found

    def _resolve(self, symbol: str, *, on: date | None, required: bool) -> Instrument | None:
        candidates = self.con.execute(
            "SELECT * FROM instrument WHERE symbol = ? ORDER BY instrument_id",
            (symbol,),
        ).fetchall()

        if not candidates and on is not None:
            historical = self.con.execute(
                "SELECT i.* FROM instrument i "
                "JOIN instrument_symbol_history h USING (instrument_id) "
                "WHERE h.symbol = ? AND h.valid_from <= ? "
                "AND (h.valid_to IS NULL OR h.valid_to >= ?) "
                "ORDER BY i.instrument_id",
                (symbol, on.isoformat(), on.isoformat()),
            ).fetchall()
            candidates = historical

        if not candidates:
            for column in ("cusip", "isin", "figi"):
                found = self.con.execute(
                    f"SELECT * FROM instrument WHERE {column} = ?",  # noqa: S608 -- interpolates fixed literals only; all values are bound
                    (symbol,),
                ).fetchall()
                if found:
                    candidates = found
                    break

        if not candidates:
            if not required:
                return None
            raise ValidationError(
                f"no instrument known as {symbol!r}" + (f" on {on.isoformat()}" if on else ""),
                code=E_INSTRUMENT_NOT_FOUND,
                remedy=(
                    f"Add it with `pt instrument add {symbol} --type equity`, or "
                    "hydrate it from a provider with `pt instrument sync`."
                ),
                symbol=symbol,
            )
        if len(candidates) > 1:
            raise ValidationError(
                f"{symbol!r} matches {len(candidates)} instruments",
                code=E_INSTRUMENT_AMBIGUOUS,
                remedy="Disambiguate by instrument id, CUSIP, or ISIN.",
                symbol=symbol,
                matches=[int(c["instrument_id"]) for c in candidates],
            )
        return self._hydrate(candidates[0])

    def symbol_history(self, instrument_id: int) -> list[tuple[str, date, date | None]]:
        """``(symbol, valid_from, valid_to)`` per period, oldest first.

        ``valid_to`` is inclusive and ``None`` while the symbol is current.
        """
        return [
            (
                str(r["symbol"]),
                date.fromisoformat(r["valid_from"]),
                date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
            )
            for r in self.con.execute(
                "SELECT symbol, valid_from, valid_to FROM instrument_symbol_history "
                "WHERE instrument_id = ? ORDER BY valid_from, symbol",
                (instrument_id,),
            )
        ]

    def add_dividend_character(self, character: DividendCharacter) -> int:
        """Record a declaration (ADR 0055). Never edited: a correction is a new row."""
        cursor = self.con.execute(
            "INSERT INTO instrument_dividend_character (instrument_id, effective_from, "
            "qualified_share, source, note, created_at, corrects_dividend_character_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                character.instrument_id,
                character.effective_from.isoformat(),
                to_text(character.qualified_share),
                character.source,
                character.note,
                self.clock.stamp(),
                character.corrects_dividend_character_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    def dividend_characters(
        self, instrument_id: int | None = None, *, include_corrected: bool = False
    ) -> list[DividendCharacter]:
        """Declarations by instrument and date: the ones in force, unless told otherwise."""
        clauses = []
        params: list[Any] = []
        if instrument_id is not None:
            clauses.append("d.instrument_id = ?")
            params.append(instrument_id)
        if not include_corrected:
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM instrument_dividend_character c "
                "WHERE c.corrects_dividend_character_id = d.dividend_character_id)"
            )
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [
            mappers.to_dividend_character(r)
            for r in self.con.execute(
                "SELECT * FROM instrument_dividend_character d"  # noqa: S608 -- fixed clauses only; values are bound
                + where
                + " ORDER BY d.instrument_id, d.effective_from, d.dividend_character_id",
                params,
            )
        ]

    def add_tax_character(self, character: TaxCharacter) -> int:
        """Record a declaration (ADR 0053 §4). Never edited: a correction is a new row."""
        cursor = self.con.execute(
            "INSERT INTO instrument_tax_character (instrument_id, effective_from, "
            "federal_exempt, state_exempt, source, note, created_at, "
            "corrects_tax_character_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                character.instrument_id,
                character.effective_from.isoformat(),
                to_text(character.federal_exempt),
                to_text(character.state_exempt),
                character.source,
                character.note,
                self.clock.stamp(),
                character.corrects_tax_character_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    def tax_characters(
        self, instrument_id: int | None = None, *, include_corrected: bool = False
    ) -> list[TaxCharacter]:
        """Declarations by instrument and date: the ones in force, unless told otherwise."""
        clauses = []
        params: list[Any] = []
        if instrument_id is not None:
            clauses.append("t.instrument_id = ?")
            params.append(instrument_id)
        if not include_corrected:
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM instrument_tax_character c "
                "WHERE c.corrects_tax_character_id = t.tax_character_id)"
            )
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [
            mappers.to_tax_character(r)
            for r in self.con.execute(
                "SELECT * FROM instrument_tax_character t"  # noqa: S608 -- fixed clauses only; values are bound
                + where
                + " ORDER BY t.instrument_id, t.effective_from, t.tax_character_id",
                params,
            )
        ]

    def all(self, *, active_only: bool = False) -> list[Instrument]:
        sql = "SELECT * FROM instrument"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY symbol"
        return [self._hydrate(r) for r in self.con.execute(sql).fetchall()]

    def rename(self, instrument_id: int, new_symbol: str, effective: date) -> None:
        """Record a symbol change without losing the old one.

        The history row is what lets a trade dated before the change still
        resolve to the right instrument.
        """
        self.con.execute(
            "UPDATE instrument_symbol_history SET valid_to = ? "
            "WHERE instrument_id = ? AND valid_to IS NULL",
            (effective.isoformat(), instrument_id),
        )
        self.con.execute(
            "INSERT INTO instrument_symbol_history (instrument_id, symbol, valid_from, "
            "is_primary, source) VALUES (?, ?, ?, 1, 'manual')",
            (instrument_id, new_symbol, effective.isoformat()),
        )
        self.con.execute(
            "UPDATE instrument SET symbol = ?, updated_at = ? WHERE instrument_id = ?",
            (new_symbol, self.clock.stamp(), instrument_id),
        )

    def periods_named(self, symbol: str) -> list[tuple[int, date, date | None]]:
        """``(instrument_id, valid_from, valid_to)`` for every period that carried *symbol*.

        ``valid_to`` is inclusive and ``None`` while the symbol is current.
        """
        return [
            (
                int(r["instrument_id"]),
                date.fromisoformat(r["valid_from"]),
                date.fromisoformat(r["valid_to"]) if r["valid_to"] else None,
            )
            for r in self.con.execute(
                "SELECT instrument_id, valid_from, valid_to FROM instrument_symbol_history "
                "WHERE symbol = ? ORDER BY instrument_id, valid_from",
                (symbol,),
            )
        ]

    def correct_symbol(self, instrument_id: int, old_symbol: str, new_symbol: str) -> None:
        """Replace a symbol recorded in error, in every period that carried it.

        ADR 0034. Not :meth:`rename`: no period is opened or closed, because
        nothing happened to the security -- the master named it wrongly, and
        the periods it named it wrongly over now name it rightly. The
        instrument row follows where the corrected symbol is the current one.
        """
        self.con.execute(
            "UPDATE instrument_symbol_history SET symbol = ? "
            "WHERE instrument_id = ? AND symbol = ?",
            (new_symbol, instrument_id, old_symbol),
        )
        self.con.execute(
            "UPDATE instrument SET symbol = ?, updated_at = ? "
            "WHERE instrument_id = ? AND symbol = ?",
            (new_symbol, self.clock.stamp(), instrument_id, old_symbol),
        )


# ── prices ───────────────────────────────────────────────────────────────────


class CorporateActionRepository(_Repository):
    """Corporate actions as recorded facts about the world.

    A REFERENCE table (ADR 0010): never rebuilt, and the parameters a replay
    needs in order to reapply an action live here rather than in the ledger
    row. That is what makes `pt rebuild` able to reproduce a split's effect --
    a ledger row saying "a split happened" is not enough to redo it, and a
    free-text note is not machine-readable.
    """

    def add(self, action: CorporateAction) -> int:
        cursor = self.con.execute(
            "INSERT INTO corporate_action (instrument_id, action_type, ex_date, "
            "record_date, pay_date, split_numerator, split_denominator, cash_amount, "
            "target_instrument_id, target_ratio, parent_fmv, target_fmv, new_symbol, "
            "source, provider_ref, applied_txn_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(instrument_id, action_type, ex_date) DO UPDATE SET "
            "split_numerator = excluded.split_numerator, "
            "split_denominator = excluded.split_denominator, "
            "cash_amount = excluded.cash_amount, "
            "target_instrument_id = excluded.target_instrument_id, "
            "target_ratio = excluded.target_ratio, "
            "parent_fmv = excluded.parent_fmv, "
            "target_fmv = excluded.target_fmv, "
            "new_symbol = excluded.new_symbol, "
            "applied_txn_id = excluded.applied_txn_id",
            (
                action.instrument_id,
                action.action_type,
                action.ex_date.isoformat(),
                action.record_date.isoformat() if action.record_date else None,
                action.pay_date.isoformat() if action.pay_date else None,
                _text(action.split_numerator),
                _text(action.split_denominator),
                _text(action.cash_amount),
                action.target_instrument_id,
                _text(action.target_ratio),
                _text(action.parent_fmv),
                _text(action.target_fmv),
                action.new_symbol,
                action.source,
                action.provider_ref,
                action.applied_txn_id,
                self.clock.stamp(),
            ),
        )
        return int(cursor.lastrowid or 0)

    def for_instrument(
        self, instrument_id: int, action_type: str, ex_date: date
    ) -> CorporateAction | None:
        """The action a ledger row refers to, by its natural key.

        Looked up by (instrument, type, date) rather than by a foreign key on
        the transaction, because the ledger is append-only: `applied_txn_id`
        can be set on the action afterwards, but the transaction cannot be
        updated to point back.
        """
        row = self.con.execute(
            "SELECT * FROM corporate_action WHERE instrument_id = ? "
            "AND action_type = ? AND ex_date = ?",
            (instrument_id, action_type, ex_date.isoformat()),
        ).fetchone()
        return None if row is None else mappers.to_corporate_action(row)

    def all(self, *, instrument_id: int | None = None) -> list[CorporateAction]:
        sql = "SELECT * FROM corporate_action"
        params: list[Any] = []
        if instrument_id is not None:
            sql += " WHERE instrument_id = ?"
            params.append(instrument_id)
        sql += " ORDER BY ex_date, corporate_action_id"
        return [mappers.to_corporate_action(r) for r in self.con.execute(sql, params)]


class StatementRepository(_Repository):
    """Custodian statement lines, and the acceptances of their disagreements. ADR 0031."""

    def record(self, position: StatementPosition) -> tuple[int, bool]:
        """Store *position*, replacing the line for its account, date and instrument.

        Returns its id and whether anything changed: a new line, or a stated
        quantity, market value or source that differs from the one stored.
        """
        before = self.get(position.account_id, position.statement_date, position.instrument_id)
        self.con.execute(
            "INSERT INTO statement_position (account_id, statement_date, instrument_id, "
            "quantity, market_value, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(account_id, statement_date, instrument_id) DO UPDATE SET "
            "quantity = excluded.quantity, market_value = excluded.market_value, "
            "source = excluded.source",
            (
                position.account_id,
                position.statement_date.isoformat(),
                position.instrument_id,
                to_text(position.quantity),
                to_text(position.market_value),
                position.source,
                self.clock.stamp(),
            ),
        )
        after = self.get(position.account_id, position.statement_date, position.instrument_id)
        assert after is not None
        changed = before is None or (before.quantity, before.market_value, before.source) != (
            after.quantity,
            after.market_value,
            after.source,
        )
        return after.statement_position_id, changed

    def get(
        self, account_id: int, statement_date: date, instrument_id: int
    ) -> StatementPosition | None:
        row = self.con.execute(
            "SELECT * FROM statement_position WHERE account_id = ? AND statement_date = ? "
            "AND instrument_id = ?",
            (account_id, statement_date.isoformat(), instrument_id),
        ).fetchone()
        return None if row is None else mappers.to_statement_position(row)

    def all(self, account_id: int | None = None) -> list[StatementPosition]:
        """Every recorded line, by date, account and instrument."""
        sql = "SELECT * FROM statement_position"
        params: list[object] = []
        if account_id is not None:
            sql += " WHERE account_id = ?"
            params.append(account_id)
        sql += " ORDER BY statement_date, account_id, instrument_id"
        return [mappers.to_statement_position(r) for r in self.con.execute(sql, params)]

    def accept(self, acceptance: PriceAcceptance) -> int:
        cursor = self.con.execute(
            "INSERT INTO price_acceptance (statement_position_id, quantity, market_value, "
            "price, price_date, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                acceptance.statement_position_id,
                to_text(acceptance.quantity),
                to_text(acceptance.market_value),
                to_text(acceptance.price),
                acceptance.price_date.isoformat(),
                acceptance.reason,
                self.clock.stamp(),
            ),
        )
        return int(cursor.lastrowid or 0)

    def acceptances(self, statement_position_id: int) -> list[PriceAcceptance]:
        """Every acceptance recorded for one line, oldest first."""
        return [
            mappers.to_price_acceptance(r)
            for r in self.con.execute(
                "SELECT * FROM price_acceptance WHERE statement_position_id = ? "
                "ORDER BY price_acceptance_id",
                (statement_position_id,),
            )
        ]


class PriceRepository(_Repository):
    def add(self, price: Price) -> int:
        """Record a price, replacing the one from the same source on the same date."""
        self.con.execute(
            "INSERT INTO price (instrument_id, price_date, price, currency, source, "
            "as_of, valuation_level, valuation_basis, is_estimate, provider_ref, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(instrument_id, price_date, source) DO UPDATE SET "
            "price = excluded.price, as_of = excluded.as_of, "
            "valuation_level = excluded.valuation_level, "
            "valuation_basis = excluded.valuation_basis, "
            "is_estimate = excluded.is_estimate, provider_ref = excluded.provider_ref",
            (
                price.instrument_id,
                price.price_date.isoformat(),
                to_text(price.price),
                price.currency,
                price.source,
                price.as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
                price.valuation_level,
                str(price.valuation_basis),
                int(price.is_estimate),
                price.provider_ref,
                self.clock.stamp(),
            ),
        )
        # Looked up, not `lastrowid`: a replacement takes the upsert's update
        # path, which leaves the last-insert rowid at some earlier row.
        row = self.con.execute(
            "SELECT price_id FROM price WHERE instrument_id = ? AND price_date = ? "
            "AND source = ?",
            (price.instrument_id, price.price_date.isoformat(), price.source),
        ).fetchone()
        return int(row["price_id"])

    def span(self, instrument_id: int) -> tuple[int, date | None, date | None]:
        """How many prices an instrument has, and the first and last dates."""
        row = self.con.execute(
            "SELECT COUNT(*) AS n, MIN(price_date) AS first, MAX(price_date) AS last "
            "FROM price WHERE instrument_id = ?",
            (instrument_id,),
        ).fetchone()
        if not row["n"]:
            return 0, None, None
        return int(row["n"]), date.fromisoformat(row["first"]), date.fromisoformat(row["last"])

    def newest_on_or_before(self, instrument_id: int, on: date) -> Price | None:
        """The most recent price at or before *on*.

        Ordered by ``price_date`` then ``price_id`` -- the second is what makes
        the result deterministic when two sources supplied the same date, and
        the `price_id` order means the most recently written wins, which is the
        provider that ran last.
        """
        row = self.con.execute(
            "SELECT * FROM price WHERE instrument_id = ? AND price_date <= ? "
            "ORDER BY price_date DESC, price_id DESC LIMIT 1",
            (instrument_id, on.isoformat()),
        ).fetchone()
        return None if row is None else mappers.to_price(row)

    def on_date(self, instrument_id: int, on: date) -> Price | None:
        row = self.con.execute(
            "SELECT * FROM price WHERE instrument_id = ? AND price_date = ? "
            "ORDER BY price_id DESC LIMIT 1",
            (instrument_id, on.isoformat()),
        ).fetchone()
        return None if row is None else mappers.to_price(row)

    def series(self, instrument_id: int, start: date, end: date) -> list[Price]:
        return [
            mappers.to_price(r)
            for r in self.con.execute(
                "SELECT * FROM price WHERE instrument_id = ? AND price_date BETWEEN ? AND ? "
                "ORDER BY price_date, price_id",
                (instrument_id, start.isoformat(), end.isoformat()),
            )
        ]


# ── the ledger ───────────────────────────────────────────────────────────────


#: Ledger rows that change what a position is called or how it is grouped, and
#: nothing a snapshot records -- no quantity, no cash (ADR 0023, ADR 0027).
_NAMES_ONLY = frozenset({TransactionType.POSITION_REGROUP, TransactionType.POSITION_LABEL})


@dataclass(frozen=True, slots=True)
class RemovedSnapshots:
    """Valuation snapshots one ledger write made stale, and removed (ADR 0024)."""

    account: str
    first: date
    last: date
    count: int


class TransactionRepository(_Repository):
    """The ledger. Append-only, enforced by trigger as well as by this class."""

    def __init__(self, con: sqlite3.Connection, clock: Clock) -> None:
        super().__init__(con, clock)
        #: What :meth:`append` removed, for the command to report. A snapshot
        #: removed in silence is valuation history lost in silence.
        self.removed_snapshots: list[RemovedSnapshots] = []

    def next_seq(self, trade_date: date) -> int:
        """The next sequence number for *trade_date*.

        Assigned from the ledger's existing maximum for that date, so a
        back-dated entry lands after same-day entries already recorded. That is
        the honest ordering: the ledger records when we learned things, and a
        later-entered trade did happen later as far as this book knows.
        """
        row = self.con.execute(
            'SELECT COALESCE(MAX(seq), 0) AS m FROM "transaction" WHERE trade_date = ?',
            (trade_date.isoformat(),),
        ).fetchone()
        return int(row["m"]) + 1

    def count_after(self, trade_date: date, seq: int) -> int:
        """How many ledger rows sort after ``(trade_date, seq)``.

        Zero means a just-appended row is the ledger's last in replay order,
        which is the only case in which deriving state incrementally gives the
        same answer as replaying the whole ledger. Anything else is a back-dated
        entry, and ADR 0016 requires the caller to rebuild instead.
        """
        row = self.con.execute(
            'SELECT COUNT(*) AS n FROM "transaction" '
            "WHERE trade_date > ? OR (trade_date = ? AND seq > ?)",
            (trade_date.isoformat(), trade_date.isoformat(), seq),
        ).fetchone()
        return int(row["n"])

    def any_after(self, on: date) -> bool:
        """Whether any ledger row is dated after *on*.

        False means stored derived state is already the state as of *on*,
        because nothing remains to be replayed past it (ADR 0021).
        """
        row = self.con.execute(
            'SELECT EXISTS (SELECT 1 FROM "transaction" WHERE trade_date > ?) AS later',
            (on.isoformat(),),
        ).fetchone()
        return bool(row["later"])

    def first_activity_date(self, account_id: int) -> date | None:
        """The account's earliest ledger row on either side, or ``None``.

        A transfer is one row filed under the account it left; the account it
        reached has no row of its own. A return that started an account at
        its own first row would miss the capital a transfer brought it
        (ADR 0040 §2).
        """
        row = self.con.execute(
            'SELECT MIN(trade_date) AS d FROM "transaction" '
            "WHERE account_id = ? OR counter_account_id = ?",
            (account_id, account_id),
        ).fetchone()
        return None if row is None or row["d"] is None else date.fromisoformat(row["d"])

    def first_trade_date(self, account_id: int) -> date | None:
        """The account's earliest ledger row, or ``None`` for an account with none.

        What an incremental import extends from. For an account seeded by a
        cutover reconstruction this is the cutover date, and a custodian row on
        or before it is already inside the seeded position (ADR 0017).
        """
        row = self.con.execute(
            'SELECT MIN(trade_date) AS d FROM "transaction" WHERE account_id = ?',
            (account_id,),
        ).fetchone()
        return None if row is None or row["d"] is None else date.fromisoformat(row["d"])

    def with_external_ref(self, account_id: int, external_ref: str) -> Transaction | None:
        """The row in *account_id* already carrying *external_ref*, if any.

        The unique index added in migration 0002 is the backstop that binds
        every writer; this is what lets a caller refuse with the colliding
        transaction named, rather than with ``UNIQUE constraint failed``.
        """
        row = self.con.execute(
            'SELECT * FROM "transaction" WHERE account_id = ? AND external_ref = ?',
            (account_id, external_ref),
        ).fetchone()
        return None if row is None else mappers.to_transaction(row)

    def refuse_if_ref_taken(
        self,
        account_id: int,
        external_ref: str | None,
        *,
        account_name: str | None = None,
    ) -> None:
        """Refuse a reference already recorded in this account.

        The unique index from migration 0002 binds regardless; this exists so
        the refusal names the transaction the caller already has rather than a
        constraint. Re-recording a source row is an ordinary thing to do by
        accident, and "which row is this a duplicate of" is the question it
        raises.

        Reported and refused, never skipped: a silent skip cannot be told apart
        from a writer that failed to produce the row at all.
        """
        if external_ref is None:
            return
        existing = self.with_external_ref(account_id, external_ref)
        if existing is None:
            return
        where = account_name or f"account {account_id}"
        raise ValidationError(
            f"{where} already has transaction {existing.txn_id} carrying external "
            f"reference {external_ref!r}",
            code=E_DUPLICATE_REF,
            remedy=(
                "Each source row is recorded once. If this is genuinely a second "
                "event, give it its own reference; if it is the same event, it is "
                "already in the ledger."
            ),
            external_ref=external_ref,
            existing_txn_id=existing.txn_id,
            existing_date=existing.trade_date.isoformat(),
        )

    def append(self, txn: Transaction) -> int:
        """Append one ledger row. There is no update and no delete.

        Every writer passes through here, so the duplicate-reference refusal
        does too -- including the corporate-action and options commands, which
        build their rows directly rather than through a service. So does the
        removal of the valuation snapshots the row makes stale (ADR 0024).

        A row that arrives without a ``created_at`` is stamped from this
        repository's clock (ADR 0035), as is every other row it writes.
        """
        self.refuse_if_ref_taken(txn.account_id, txn.external_ref)
        # `accrued_interest` (schema 12) is named only when the row carries one,
        # so a row without it is the INSERT it was before the column existed.
        # Every file is migrated before it is written to; this is what lets a
        # test still build a pre-12 file through this repository.
        extra = ", accrued_interest" if txn.accrued_interest is not None else ""
        cursor = self.con.execute(
            'INSERT INTO "transaction" (account_id, trade_date, settlement_date, seq, '  # noqa: S608 -- one fixed column name, no values
            "txn_type, instrument_id, quantity, price, gross_amount, fees, commissions, "
            "taxes_withheld, withholding_reclaimable, fee_class, net_cash_effect, "
            "position_id, counter_account_id, related_txn_id, reverses_txn_id, "
            "lot_selection, relief_method, ex_date, pay_date, is_qualified, note, "
            "external_ref, source, original_basis, original_acquired_date, "
            f"basis_source, basis_assumption, strategy_type, label, created_at{extra}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            f"?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?{', ?' if extra else ''})",
            (
                txn.account_id,
                txn.trade_date.isoformat(),
                txn.settlement_date.isoformat() if txn.settlement_date else None,
                txn.seq,
                str(txn.txn_type),
                txn.instrument_id,
                _text(txn.quantity),
                _text(txn.price),
                _text(txn.gross_amount),
                to_text(txn.fees),
                to_text(txn.commissions),
                to_text(txn.taxes_withheld),
                _text(txn.withholding_reclaimable),
                str(txn.fee_class) if txn.fee_class else None,
                to_text(txn.net_cash_effect),
                txn.position_id,
                txn.counter_account_id,
                txn.related_txn_id,
                txn.reverses_txn_id,
                txn.lot_selection,
                str(txn.relief_method) if txn.relief_method else None,
                txn.ex_date.isoformat() if txn.ex_date else None,
                txn.pay_date.isoformat() if txn.pay_date else None,
                None if txn.is_qualified is None else int(txn.is_qualified),
                txn.note,
                txn.external_ref,
                str(txn.source),
                _text(txn.original_basis),
                (
                    txn.original_acquired_date.isoformat()
                    if txn.original_acquired_date
                    else None
                ),
                str(txn.basis_source) if txn.basis_source else None,
                txn.basis_assumption,
                str(txn.strategy_type) if txn.strategy_type else None,
                txn.label,
                txn.created_at or self.clock.stamp(),
                *((_text(txn.accrued_interest),) if extra else ()),
            ),
        )
        self._remove_stale_snapshots(txn)
        return int(cursor.lastrowid or 0)

    def _remove_stale_snapshots(self, txn: Transaction) -> None:
        """Remove every stored snapshot *txn* changes. ADR 0024.

        A snapshot describes an account at the end of its date. A row dated D
        changes every snapshot of every account it touches dated D or later --
        a distribution from its ex-date, because it accrues from there
        (``Transaction.values_from``) -- and a reversal also changes them from
        the date of the entry it
        reverses, because :func:`effective_ledger` nets that entry out of
        history rather than unwinding it on the reversal's date (ADR 0021).

        Here rather than in a service because this is the one write every
        ledger writer goes through, which is what makes it impossible to skip.
        A regroup or a label is exempt, and so is its reversal: it changes no
        quantity and no cash (ADR 0023, ADR 0027), and a snapshot records
        neither positions nor their names.
        """
        affected = [txn]
        if txn.txn_type is TransactionType.REVERSAL and txn.reverses_txn_id is not None:
            original = self.get(txn.reverses_txn_id)
            if original is not None:
                affected.append(original)
        if any(row.txn_type in _NAMES_ONLY for row in affected):
            return

        # A distribution accrues from its ex-date, before the row's own date
        # (ADR 0040 §13.2), so the snapshots that accrued it, or should have,
        # change from there.
        since = min(row.values_from for row in affected)
        accounts = sorted(
            {
                side
                for row in affected
                for side in (row.account_id, row.counter_account_id)
                if side is not None
            }
        )
        for account_id in accounts:
            dates = [
                date.fromisoformat(str(row["snapshot_date"]))
                for row in self.con.execute(
                    "SELECT snapshot_date FROM valuation_snapshot "
                    "WHERE account_id = ? AND snapshot_date >= ? ORDER BY snapshot_date",
                    (account_id, since.isoformat()),
                )
            ]
            if not dates:
                continue
            # Children first: neither table cascades from valuation_snapshot.
            for child in ("snapshot_flow", "valuation_snapshot_price"):
                self.con.execute(
                    f"DELETE FROM {child} WHERE snapshot_id IN ("  # noqa: S608 -- fixed literal list
                    "SELECT snapshot_id FROM valuation_snapshot "
                    "WHERE account_id = ? AND snapshot_date >= ?)",
                    (account_id, since.isoformat()),
                )
            self.con.execute(
                "DELETE FROM valuation_snapshot WHERE account_id = ? AND snapshot_date >= ?",
                (account_id, since.isoformat()),
            )
            name = self.con.execute(
                "SELECT name FROM account WHERE account_id = ?", (account_id,)
            ).fetchone()
            self.removed_snapshots.append(
                RemovedSnapshots(
                    account=str(name["name"]) if name is not None else str(account_id),
                    first=dates[0],
                    last=dates[-1],
                    count=len(dates),
                )
            )

    def get(self, txn_id: int) -> Transaction | None:
        row = self.con.execute(
            'SELECT * FROM "transaction" WHERE txn_id = ?', (txn_id,)
        ).fetchone()
        return None if row is None else mappers.to_transaction(row)

    def reversal_of(self, txn_id: int) -> Transaction | None:
        """The entry that reverses *txn_id*, if one does: the first, by id."""
        row = self.con.execute(
            'SELECT * FROM "transaction" WHERE reverses_txn_id = ? ORDER BY txn_id LIMIT 1',
            (txn_id,),
        ).fetchone()
        return None if row is None else mappers.to_transaction(row)

    def in_ledger_order(
        self,
        *,
        until: date | None = None,
        account_id: int | None = None,
    ) -> list[Transaction]:
        """Every transaction in replay order: ``(trade_date, seq, txn_id)``.

        This ordering is the replay contract (ADR 0010). Not ``created_at``,
        which is a wall clock and not a total order across machines.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if until is not None:
            clauses.append("trade_date <= ?")
            params.append(until.isoformat())
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [
            mappers.to_transaction(r)
            for r in self.con.execute(
                f'SELECT * FROM "transaction"{where}'  # noqa: S608 -- interpolates fixed literals only; all values are bound
                " ORDER BY trade_date, seq, txn_id",
                params,
            )
        ]

    def by_external_ref(self, external_ref: str) -> list[Transaction]:
        """Used for duplicate detection on import."""
        return [
            mappers.to_transaction(r)
            for r in self.con.execute(
                'SELECT * FROM "transaction" WHERE external_ref = ? ORDER BY trade_date, seq',
                (external_ref,),
            )
        ]

    def count(self) -> int:
        row = self.con.execute('SELECT COUNT(*) AS n FROM "transaction"').fetchone()
        return int(row["n"])


# ── positions and lots ───────────────────────────────────────────────────────


class PositionRepository(_Repository):
    def add(self, position: Position) -> int:
        cursor = self.con.execute(
            "INSERT INTO position (account_id, strategy_type, opened_date, closed_date, "
            "status, label, note, opened_txn_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                position.account_id,
                str(position.strategy_type),
                position.opened_date.isoformat(),
                position.closed_date.isoformat() if position.closed_date else None,
                str(position.status),
                position.label,
                position.note,
                position.opened_txn_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    def add_leg(self, leg: PositionLeg) -> int:
        cursor = self.con.execute(
            "INSERT INTO position_leg (position_id, instrument_id, role, sign, quantity, "
            "opened_date, closed_date, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                leg.position_id,
                leg.instrument_id,
                str(leg.role),
                leg.sign,
                to_text(leg.quantity),
                leg.opened_date.isoformat(),
                leg.closed_date.isoformat() if leg.closed_date else None,
                str(leg.status),
            ),
        )
        return int(cursor.lastrowid or 0)

    def get(self, position_id: int) -> Position | None:
        row = self.con.execute(
            "SELECT * FROM position WHERE position_id = ?", (position_id,)
        ).fetchone()
        if row is None:
            return None
        return mappers.to_position(row, tuple(self.legs(position_id)))

    def legs(self, position_id: int) -> list[PositionLeg]:
        return [
            mappers.to_position_leg(r)
            for r in self.con.execute(
                "SELECT * FROM position_leg WHERE position_id = ? ORDER BY leg_id",
                (position_id,),
            )
        ]

    def leg_for(
        self, account_id: int, instrument_id: int, *, open_only: bool = True
    ) -> PositionLeg | None:
        """The open leg for an instrument in an account, if there is exactly one.

        Used to apply the documented default when a trade names no position.
        """
        sql = (
            "SELECT l.* FROM position_leg l JOIN position p USING (position_id) "
            "WHERE p.account_id = ? AND l.instrument_id = ?"
        )
        if open_only:
            sql += " AND l.status = 'open'"
        sql += " ORDER BY l.leg_id"
        rows = self.con.execute(sql, (account_id, instrument_id)).fetchall()
        return mappers.to_position_leg(rows[0]) if len(rows) == 1 else None

    def all(self, *, account_id: int | None = None, open_only: bool = False) -> list[Position]:
        clauses: list[str] = []
        params: list[Any] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        if open_only:
            clauses.append("status = 'open'")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.con.execute(
            f"SELECT * FROM position{where} ORDER BY position_id",  # noqa: S608 -- interpolates fixed literals only; all values are bound
            params,
        ).fetchall()
        return [mappers.to_position(r, tuple(self.legs(int(r["position_id"])))) for r in rows]

    def update_leg_quantity(self, leg_id: int, quantity: Decimal) -> None:
        self.con.execute(
            "UPDATE position_leg SET quantity = ? WHERE leg_id = ?",
            (to_text(quantity), leg_id),
        )

    def close_leg(self, leg_id: int, on: date) -> None:
        self.con.execute(
            "UPDATE position_leg SET status = 'closed', closed_date = ?, quantity = '0' "
            "WHERE leg_id = ?",
            (on.isoformat(), leg_id),
        )

    def close_position(self, position_id: int, on: date) -> None:
        self.con.execute(
            "UPDATE position SET status = 'closed', closed_date = ? WHERE position_id = ?",
            (on.isoformat(), position_id),
        )

    def set_label(self, position_id: int, label: str | None) -> None:
        """Name a position, or clear its name. Replay's, for ``position_label``.

        Derived state like the rest of the row: a label set anywhere but in
        replay is gone after the next rebuild (ADR 0027).
        """
        self.con.execute(
            "UPDATE position SET label = ? WHERE position_id = ?", (label, position_id)
        )

    def set_strategy(self, position_id: int, strategy_type: str) -> None:
        """Restate a position's strategy after a regroup.

        Touches only the container's label for the trader's intent -- no leg,
        no lot, and no basis figure (ADR 0009).
        """
        self.con.execute(
            "UPDATE position SET strategy_type = ? WHERE position_id = ?",
            (strategy_type, position_id),
        )

    def leg(self, leg_id: int) -> PositionLeg | None:
        row = self.con.execute(
            "SELECT * FROM position_leg WHERE leg_id = ?", (leg_id,)
        ).fetchone()
        return None if row is None else mappers.to_position_leg(row)

    def position_id_for_leg(self, leg_id: int) -> int | None:
        """The position a leg belongs to.

        Exists so that `services/` never writes SQL: the replay engine needs
        this to decide whether closing a leg closes its position, and
        ADR 0002 keeps every query in this layer.
        """
        row = self.con.execute(
            "SELECT position_id FROM position_leg WHERE leg_id = ?", (leg_id,)
        ).fetchone()
        return None if row is None else int(row["position_id"])

    def move_leg(self, leg_id: int, position_id: int) -> None:
        """Regroup a leg, and the denormalised position id its lots carry.

        No quantity, basis or holding period is touched (ADR 0009); the lots'
        copy of the position id moves with the leg so the two never disagree.
        Called by replay for a ``position_regroup`` row (ADR 0023), never as an
        edit of its own -- derived state changed outside replay is undone by
        the next rebuild.
        """
        self.con.execute(
            "UPDATE position_leg SET position_id = ? WHERE leg_id = ?",
            (position_id, leg_id),
        )
        self.con.execute(
            "UPDATE lot SET position_id = ? WHERE leg_id = ?",
            (position_id, leg_id),
        )

    def opened_by(self, txn_id: int) -> Position | None:
        """The position a ledger row opened: its identity across rebuilds.

        ``position_id`` is a surrogate key that a rebuild replaying in a
        different order renumbers. The opening transaction is in the ledger and
        does not move, so that is how a ledger row names a position (ADR 0023).
        """
        row = self.con.execute(
            "SELECT position_id FROM position WHERE opened_txn_id = ?", (txn_id,)
        ).fetchone()
        return None if row is None else self.get(int(row["position_id"]))


class LotRepository(_Repository):
    def add(self, lot: Lot) -> int:
        cursor = self.con.execute(
            "INSERT INTO lot (leg_id, position_id, instrument_id, account_id, open_date, "
            "open_txn_id, lot_key, original_quantity, remaining_quantity, per_unit_price, "
            "allocated_fees, original_cost_basis, adjusted_cost_basis, "
            "holding_period_start, is_short, status, closed_date, "
            "basis_source, basis_assumption) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lot.leg_id,
                lot.position_id,
                lot.instrument_id,
                lot.account_id,
                lot.open_date.isoformat(),
                lot.open_txn_id,
                lot.lot_key,
                to_text(lot.original_quantity),
                to_text(lot.remaining_quantity),
                to_text(lot.per_unit_price),
                to_text(lot.allocated_fees),
                to_text(lot.original_cost_basis),
                to_text(lot.adjusted_cost_basis),
                lot.holding_period_start.isoformat(),
                int(lot.is_short),
                str(lot.status),
                lot.closed_date.isoformat() if lot.closed_date else None,
                str(lot.basis_source),
                lot.basis_assumption,
            ),
        )
        return int(cursor.lastrowid or 0)

    def get(self, lot_id: int) -> Lot | None:
        row = self.con.execute("SELECT * FROM lot WHERE lot_id = ?", (lot_id,)).fetchone()
        if row is None:
            return None
        return mappers.to_lot(row, tuple(self.adjustments(lot_id)))

    def by_key(self, lot_key: str) -> Lot | None:
        """The lot with lineage *lot_key* (ADR 0036), open or closed."""
        row = self.con.execute("SELECT * FROM lot WHERE lot_key = ?", (lot_key,)).fetchone()
        if row is None:
            return None
        return mappers.to_lot(row, tuple(self.adjustments(int(row["lot_id"]))))

    def lots_of(self, account_id: int, instrument_id: int) -> list[Lot]:
        """Every lot of *instrument_id* in *account_id*, closed ones included, by open date."""
        return [
            mappers.to_lot(r)
            for r in self.con.execute(
                "SELECT * FROM lot WHERE account_id = ? AND instrument_id = ? "
                "ORDER BY open_date, lot_id",
                (account_id, instrument_id),
            )
        ]

    def open_lots(
        self, account_id: int, instrument_id: int, *, as_of: date | None = None
    ) -> list[Lot]:
        """Open lots for one instrument in one account, oldest first.

        Ordered by ``(open_date, lot_id)`` here so that the engine receives a
        stable sequence; the relief method reorders as it needs. Money is not
        ordered in SQL -- HIFO and LOFO sort in ``Decimal``, in the engine.
        """
        sql = (
            "SELECT * FROM lot WHERE account_id = ? AND instrument_id = ? "
            "AND status <> 'closed'"
        )
        params: list[Any] = [account_id, instrument_id]
        if as_of is not None:
            sql += " AND open_date <= ?"
            params.append(as_of.isoformat())
        sql += " ORDER BY open_date, lot_id"
        return [
            mappers.to_lot(r, tuple(self.adjustments(int(r["lot_id"]))))
            for r in self.con.execute(sql, params)
        ]

    def acquired_between(
        self, instrument_ids: set[int] | None, start: date, end: date
    ) -> list[Lot]:
        """Long lots opened from *start* to *end*, in any account.

        Of *instrument_ids*, or of every instrument when it is None. Open or
        closed: ADR 0037 matches the shares a lot acquired, including those
        since disposed of. Ordered by acquisition, then the opening row.
        """
        if instrument_ids is not None and not instrument_ids:
            return []
        ids = sorted(instrument_ids) if instrument_ids is not None else []
        within = f"instrument_id IN ({', '.join('?' for _ in ids)}) AND " if ids else ""
        rows = self.con.execute(
            f"SELECT * FROM lot WHERE {within}is_short = 0 "  # noqa: S608 -- placeholders only
            "AND open_date BETWEEN ? AND ? ORDER BY open_date, open_txn_id, lot_key",
            (*ids, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [mappers.to_lot(r, tuple(self.adjustments(int(r["lot_id"])))) for r in rows]

    def dispositions_between(
        self, instrument_ids: set[int], start: date, end: date
    ) -> list[LotDisposition]:
        """Dispositions of *instrument_ids* from *start* to *end*, any account."""
        if not instrument_ids:
            return []
        marks = ", ".join("?" for _ in instrument_ids)
        return [
            mappers.to_disposition(r)
            for r in self.con.execute(
                f"SELECT * FROM lot_disposition WHERE instrument_id IN ({marks}) "  # noqa: S608 -- placeholders only
                "AND disposition_date BETWEEN ? AND ? "
                "ORDER BY disposition_date, disposition_id",
                (*sorted(instrument_ids), start.isoformat(), end.isoformat()),
            )
        ]

    def split_from(self, lot_key: str) -> list[Lot]:
        """Lots split off *lot_key* by wash-sale pairings, open or closed. ADR 0037."""
        prefix = f"{lot_key}~"
        return [
            mappers.to_lot(r)
            for r in self.con.execute(
                "SELECT * FROM lot WHERE substr(lot_key, 1, ?) = ? ORDER BY lot_key",
                (len(prefix), prefix),
            )
        ]

    def update_split(self, lot: Lot) -> None:
        """Store a lot that shares were split off. ADR 0037."""
        self.con.execute(
            "UPDATE lot SET original_quantity = ?, remaining_quantity = ?, "
            "per_unit_price = ?, allocated_fees = ?, original_cost_basis = ?, "
            "adjusted_cost_basis = ?, status = ?, closed_date = ? WHERE lot_id = ?",
            (
                to_text(lot.original_quantity),
                to_text(lot.remaining_quantity),
                to_text(lot.per_unit_price),
                to_text(lot.allocated_fees),
                to_text(lot.original_cost_basis),
                to_text(lot.adjusted_cost_basis),
                str(lot.status),
                lot.closed_date.isoformat() if lot.closed_date else None,
                lot.lot_id,
            ),
        )

    def by_leg(self, leg_id: int, *, open_only: bool = True) -> list[Lot]:
        sql = "SELECT * FROM lot WHERE leg_id = ?"
        if open_only:
            sql += " AND status <> 'closed'"
        sql += " ORDER BY open_date, lot_id"
        return [mappers.to_lot(r) for r in self.con.execute(sql, (leg_id,))]

    def update_after_disposition(self, lot: Lot) -> None:
        self.con.execute(
            "UPDATE lot SET remaining_quantity = ?, adjusted_cost_basis = ?, "
            "status = ?, closed_date = ? WHERE lot_id = ?",
            (
                to_text(lot.remaining_quantity),
                to_text(lot.adjusted_cost_basis),
                str(lot.status),
                lot.closed_date.isoformat() if lot.closed_date else None,
                lot.lot_id,
            ),
        )

    def update_basis(self, lot: Lot) -> None:
        self.con.execute(
            "UPDATE lot SET original_quantity = ?, remaining_quantity = ?, "
            "per_unit_price = ?, adjusted_cost_basis = ?, holding_period_start = ? "
            "WHERE lot_id = ?",
            (
                to_text(lot.original_quantity),
                to_text(lot.remaining_quantity),
                to_text(lot.per_unit_price),
                to_text(lot.adjusted_cost_basis),
                lot.holding_period_start.isoformat(),
                lot.lot_id,
            ),
        )

    def add_adjustment(self, adjustment: BasisAdjustment) -> int:
        cursor = self.con.execute(
            "INSERT INTO lot_basis_adjustment (lot_id, adjustment_date, reason, "
            "basis_delta, quantity_delta, holding_period_start_after, txn_id, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                adjustment.lot_id,
                adjustment.adjustment_date.isoformat(),
                str(adjustment.reason),
                to_text(adjustment.basis_delta),
                to_text(adjustment.quantity_delta),
                (
                    adjustment.holding_period_start_after.isoformat()
                    if adjustment.holding_period_start_after
                    else None
                ),
                adjustment.txn_id,
                adjustment.note,
            ),
        )
        return int(cursor.lastrowid or 0)

    def adjustments(self, lot_id: int) -> list[BasisAdjustment]:
        return [
            mappers.to_basis_adjustment(r)
            for r in self.con.execute(
                "SELECT * FROM lot_basis_adjustment WHERE lot_id = ? "
                "ORDER BY adjustment_date, adjustment_id",
                (lot_id,),
            )
        ]

    # ── dispositions ─────────────────────────────────────────────────────────

    def add_disposition(self, disposition: LotDisposition) -> int:
        cursor = self.con.execute(
            "INSERT INTO lot_disposition (lot_id, txn_id, account_id, instrument_id, "
            "disposition_date, quantity, proceeds, allocated_fees, cost_basis_relieved, "
            "realized_gain, holding_period, days_held, relief_method, "
            "wash_sale_deferred) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                disposition.lot_id,
                disposition.txn_id,
                disposition.account_id,
                disposition.instrument_id,
                disposition.disposition_date.isoformat(),
                to_text(disposition.quantity),
                to_text(disposition.proceeds),
                to_text(disposition.allocated_fees),
                to_text(disposition.cost_basis_relieved),
                to_text(disposition.realized_gain),
                str(disposition.holding_period),
                disposition.days_held,
                str(disposition.relief_method),
                _text(disposition.wash_sale_deferred),
            ),
        )
        return int(cursor.lastrowid or 0)

    def dispositions(
        self,
        *,
        account_id: int | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[LotDisposition]:
        clauses: list[str] = []
        params: list[Any] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        if start is not None:
            clauses.append("disposition_date >= ?")
            params.append(start.isoformat())
        if end is not None:
            clauses.append("disposition_date <= ?")
            params.append(end.isoformat())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [
            mappers.to_disposition(r)
            for r in self.con.execute(
                f"SELECT * FROM lot_disposition{where}"  # noqa: S608 -- interpolates fixed literals only; all values are bound
                " ORDER BY disposition_date, disposition_id",
                params,
            )
        ]

    def methods_used_for(self, instrument_id: int) -> set[str]:
        """Relief methods already applied to an instrument.

        Feeds the average-cost/spec-ID conflict check.
        """
        return {
            str(r["relief_method"])
            for r in self.con.execute(
                "SELECT DISTINCT relief_method FROM lot_disposition WHERE instrument_id = ?",
                (instrument_id,),
            )
        }

    def add_realized_gain(self, gain: RealizedGain) -> int:
        cursor = self.con.execute(
            "INSERT INTO realized_gain (disposition_id, account_id, instrument_id, "
            "tax_year, disposition_date, holding_period, proceeds, cost_basis, gain, "
            "wash_sale_disallowed, rate_id, federal_rate, state_rate, niit_rate, "
            "estimated_tax, is_taxable) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gain.disposition_id,
                gain.account_id,
                gain.instrument_id,
                gain.tax_year,
                gain.disposition_date.isoformat(),
                str(gain.holding_period),
                to_text(gain.proceeds),
                to_text(gain.cost_basis),
                to_text(gain.gain),
                to_text(gain.wash_sale_disallowed),
                gain.rate_id,
                _text(gain.federal_rate),
                _text(gain.state_rate),
                _text(gain.niit_rate),
                _text(gain.estimated_tax),
                int(gain.is_taxable),
            ),
        )
        return int(cursor.lastrowid or 0)

    def disposition(self, disposition_id: int) -> LotDisposition | None:
        row = self.con.execute(
            "SELECT * FROM lot_disposition WHERE disposition_id = ?", (disposition_id,)
        ).fetchone()
        return mappers.to_disposition(row) if row is not None else None

    def set_wash_sale_deferred(self, disposition_id: int, amount: Decimal | None) -> None:
        """ADR 0037. What of a disposition's loss wash sales disallow."""
        self.con.execute(
            "UPDATE lot_disposition SET wash_sale_deferred = ? WHERE disposition_id = ?",
            (_text(amount), disposition_id),
        )

    def replace_realized_gain(self, gain: RealizedGain) -> None:
        """Restate a disposition's gain row, as a later wash-sale pairing does.

        Derived state, rewritten by replay: a replacement bought after a loss
        sale disallows part of a loss already estimated (ADR 0037).
        """
        self.con.execute(
            "DELETE FROM realized_gain WHERE disposition_id = ?", (gain.disposition_id,)
        )
        self.add_realized_gain(gain)

    def realized_gains(
        self, *, tax_year: int | None = None, account_id: int | None = None
    ) -> list[RealizedGain]:
        clauses: list[str] = []
        params: list[Any] = []
        if tax_year is not None:
            clauses.append("tax_year = ?")
            params.append(tax_year)
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(f'g.{c}' for c in clauses)}" if clauses else ""
        # Joined to the lot rather than stored on the gain: ADR 0017 §3 needs
        # every reported gain to carry where its basis came from, and the lot is
        # where that fact lives. An INNER join is right -- a realized gain
        # without the disposition and lot behind it is a broken file, not a row
        # to render with a missing column.
        return [
            mappers.to_realized_gain(r)
            for r in self.con.execute(
                "SELECT g.*, l.basis_source FROM realized_gain g "  # noqa: S608 -- interpolates fixed literals only; all values are bound
                "JOIN lot_disposition d ON d.disposition_id = g.disposition_id "
                "JOIN lot l ON l.lot_id = d.lot_id"
                f"{where} ORDER BY g.disposition_date, g.realized_gain_id",
                params,
            )
        ]


class WashSaleRepository(_Repository):
    """Pairings of a loss with the replacement shares that disallow it. ADR 0037.

    Derived state: written by replay, emptied by `clear_derived`.
    """

    def add(self, wash: WashSale) -> int:
        cursor = self.con.execute(
            "INSERT INTO wash_sale (disposition_id, txn_id, account_id, sold_lot_key, "
            "sale_date, replacement_lot_key, replacement_date, quantity, disallowed, "
            "status, days_absorbed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                wash.disposition_id,
                wash.txn_id,
                wash.account_id,
                wash.sold_lot_key,
                wash.sale_date.isoformat(),
                wash.replacement_lot_key,
                wash.replacement_date.isoformat(),
                to_text(wash.quantity),
                to_text(wash.disallowed),
                str(wash.status),
                wash.days_absorbed,
            ),
        )
        return int(cursor.lastrowid or 0)

    def for_disposition(self, disposition_id: int) -> list[WashSale]:
        return [
            mappers.to_wash_sale(r)
            for r in self.con.execute(
                "SELECT * FROM wash_sale WHERE disposition_id = ? ORDER BY wash_sale_id",
                (disposition_id,),
            )
        ]

    def for_replacement(self, lot_key: str) -> list[WashSale]:
        return [
            mappers.to_wash_sale(r)
            for r in self.con.execute(
                "SELECT * FROM wash_sale WHERE replacement_lot_key = ? ORDER BY wash_sale_id",
                (lot_key,),
            )
        ]

    def all(self, *, sale_year: int | None = None) -> list[WashSale]:
        sql = "SELECT * FROM wash_sale"
        params: tuple[Any, ...] = ()
        if sale_year is not None:
            sql += " WHERE substr(sale_date, 1, 4) = ?"
            params = (f"{sale_year:04d}",)
        return [
            mappers.to_wash_sale(r)
            for r in self.con.execute(sql + " ORDER BY sale_date, wash_sale_id", params)
        ]


class EquivalenceRepository(_Repository):
    """Instruments the owner declared substantially identical. ADR 0037.

    Reference state: never written by a rebuild.
    """

    def add(self, first: int, second: int, *, reason: str) -> int:
        low, high = sorted((first, second))
        cursor = self.con.execute(
            "INSERT INTO instrument_equivalence (instrument_a_id, instrument_b_id, "
            "reason, created_at) VALUES (?, ?, ?, ?)",
            (low, high, reason, self.clock.stamp()),
        )
        return int(cursor.lastrowid or 0)

    def all(self) -> list[InstrumentEquivalence]:
        return [
            mappers.to_instrument_equivalence(r)
            for r in self.con.execute(
                "SELECT * FROM instrument_equivalence ORDER BY equivalence_id"
            )
        ]

    def equivalents_of(self, instrument_id: int) -> set[int]:
        """Instruments declared substantially identical to *instrument_id*.

        Direct declarations only. Equivalence is not taken to be transitive:
        two instruments each declared identical to a third are not thereby
        declared identical to each other.
        """
        found: set[int] = set()
        for row in self.con.execute(
            "SELECT instrument_a_id, instrument_b_id FROM instrument_equivalence "
            "WHERE instrument_a_id = ? OR instrument_b_id = ?",
            (instrument_id, instrument_id),
        ):
            found.update((int(row[0]), int(row[1])))
        found.discard(instrument_id)
        return found


# ── balances and valuations ──────────────────────────────────────────────────


#: The columns of a stored snapshot that :func:`_snapshot_values` fills, in
#: order. One list for writing and for reading back, so `pt validate` compares
#: exactly what `pt value` wrote (ADR 0024).
_SNAPSHOT_FIELDS: tuple[str, ...] = (
    "beginning_market_value",
    "ending_market_value",
    "securities_value",
    "cash_balance",
    "margin_loan",
    "accrued_interest",
    "accrued_dividends",
    "accrued_income",
    "external_flow_account",
    "external_flow_portfolio",
    "income_amount",
    "fees_amount",
    "level5_market_value",
    "is_complete",
    "uses_estimates",
)
_PRICE_FIELDS: tuple[str, ...] = (
    "instrument_id",
    "price_id",
    "price",
    "quantity",
    "market_value",
    "source",
    "as_of",
    "valuation_level",
    "is_estimate",
    "staleness_days",
)
_FLOW_FIELDS: tuple[str, ...] = (
    "txn_id",
    "account_id",
    "flow_date",
    "level",
    "classification",
    "amount",
    "is_large",
    "is_in_kind",
)


def _snapshot_values(snapshot: ValuationSnapshot) -> tuple[Any, ...]:
    return (
        to_text(snapshot.beginning_market_value),
        to_text(snapshot.ending_market_value),
        to_text(snapshot.securities_value),
        to_text(snapshot.cash_balance),
        to_text(snapshot.margin_loan),
        to_text(snapshot.accrued_interest),
        to_text(snapshot.accrued_dividends),
        to_text(snapshot.accrued_income),
        to_text(snapshot.external_flow_account),
        to_text(snapshot.external_flow_portfolio),
        to_text(snapshot.income_amount),
        to_text(snapshot.fees_amount),
        to_text(snapshot.level5_market_value),
        int(snapshot.is_complete),
        int(snapshot.uses_estimates),
    )


def _price_values(entry: SnapshotPrice) -> tuple[Any, ...]:
    return (
        entry.instrument_id,
        entry.price_id,
        to_text(entry.price),
        to_text(entry.quantity),
        to_text(entry.market_value),
        entry.source,
        entry.as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        entry.valuation_level,
        int(entry.is_estimate),
        entry.staleness_days,
    )


def _flow_values(flow: CashFlow) -> tuple[Any, ...]:
    # Every stored flow is external, at the level it records (ADR 0007): a
    # snapshot keeps its flows at both levels, because a portfolio-level
    # return weights each flow by its own sign (ADR 0040).
    return (
        flow.txn_id,
        flow.account_id,
        flow.flow_date.isoformat(),
        flow.level.value,
        "external",
        to_text(flow.amount),
        int(flow.is_large),
        int(flow.is_in_kind),
    )


def _record(
    snapshot: tuple[Any, ...],
    prices: list[tuple[Any, ...]],
    flows: list[tuple[Any, ...]],
) -> dict[str, Any]:
    """One comparable form for a snapshot: every value as text, rows sorted."""

    def text(values: tuple[Any, ...]) -> tuple[str, ...]:
        return tuple("" if value is None else str(value) for value in values)

    return {
        **dict(zip(_SNAPSHOT_FIELDS, text(snapshot), strict=True)),
        "prices": sorted(text(entry) for entry in prices),
        "flows": sorted(text(flow) for flow in flows),
    }


def _price_label(price: Any, is_estimate: Any, level: Any) -> str:
    estimate = " (estimate)" if int(is_estimate) else ""
    return f"{price}{estimate} at level {level}"


class ValuationRepository(_Repository):
    def set_cash(
        self,
        account_id: int,
        balance: Decimal,
        *,
        currency: str = "USD",
        margin_loan: Decimal | None = None,
        last_txn_id: int | None = None,
    ) -> None:
        self.con.execute(
            "INSERT INTO cash_balance (account_id, currency, balance, margin_loan, "
            "last_txn_id) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(account_id, currency) DO UPDATE SET balance = excluded.balance, "
            "margin_loan = excluded.margin_loan, last_txn_id = excluded.last_txn_id",
            (
                account_id,
                currency,
                to_text(balance),
                to_text(margin_loan if margin_loan is not None else Decimal("0.00")),
                last_txn_id,
            ),
        )

    def cash(self, account_id: int, *, currency: str = "USD") -> tuple[Decimal, Decimal]:
        """Return ``(cash, margin_loan)``, defaulting to zero for a new account."""
        row = self.con.execute(
            "SELECT balance, margin_loan FROM cash_balance "
            "WHERE account_id = ? AND currency = ?",
            (account_id, currency),
        ).fetchone()
        if row is None:
            return Decimal("0.00"), Decimal("0.00")
        return mappers.to_decimal(row["balance"]), mappers.to_decimal(row["margin_loan"])

    def save_snapshot(self, snapshot: ValuationSnapshot) -> int:
        fields = ", ".join(_SNAPSHOT_FIELDS)
        updates = ", ".join(f"{name} = excluded.{name}" for name in _SNAPSHOT_FIELDS)
        self.con.execute(
            f"INSERT INTO valuation_snapshot (account_id, snapshot_date, {fields}) "  # noqa: S608 -- columns from _SNAPSHOT_FIELDS
            f"VALUES (?, ?, {', '.join('?' for _ in _SNAPSHOT_FIELDS)}) "
            f"ON CONFLICT(account_id, snapshot_date) DO UPDATE SET {updates}",
            (
                snapshot.account_id,
                snapshot.snapshot_date.isoformat(),
                *_snapshot_values(snapshot),
            ),
        )
        # Looked up, never taken from `lastrowid`. When the upsert updates,
        # SQLite leaves the connection's last-insert rowid at whatever was
        # inserted before -- typically the previous snapshot's last price or
        # flow row -- and the price set below would be written under that id,
        # over another snapshot's.
        row = self.con.execute(
            "SELECT snapshot_id FROM valuation_snapshot "
            "WHERE account_id = ? AND snapshot_date = ?",
            (snapshot.account_id, snapshot.snapshot_date.isoformat()),
        ).fetchone()
        snapshot_id = int(row["snapshot_id"])

        # The price set is rewritten wholesale: a rebuilt snapshot consumed a
        # different set of prices, and a merge would leave the old ones behind
        # (PORT-GIPS-J03 wants the set that produced THIS figure).
        self.con.execute(
            "DELETE FROM valuation_snapshot_price WHERE snapshot_id = ?", (snapshot_id,)
        )
        for entry in snapshot.prices:
            self.con.execute(
                f"INSERT INTO valuation_snapshot_price (snapshot_id, "  # noqa: S608 -- columns from _PRICE_FIELDS
                f"{', '.join(_PRICE_FIELDS)}) "
                f"VALUES (?, {', '.join('?' for _ in _PRICE_FIELDS)})",
                (snapshot_id, *_price_values(entry)),
            )

        self.con.execute("DELETE FROM snapshot_flow WHERE snapshot_id = ?", (snapshot_id,))
        for flow in snapshot.flows:
            self.con.execute(
                f"INSERT INTO snapshot_flow (snapshot_id, {', '.join(_FLOW_FIELDS)}) "  # noqa: S608 -- columns from _FLOW_FIELDS
                f"VALUES (?, {', '.join('?' for _ in _FLOW_FIELDS)})",
                (snapshot_id, *_flow_values(flow)),
            )
        return snapshot_id

    # ── checking what was stored (ADR 0024) ──────────────────────────────────

    def stored_snapshots(self) -> list[tuple[int, int, date]]:
        """``(snapshot_id, account_id, snapshot_date)`` of every snapshot, oldest first."""
        return [
            (int(row["snapshot_id"]), int(row["account_id"]), date.fromisoformat(row["d"]))
            for row in self.con.execute(
                "SELECT snapshot_id, account_id, snapshot_date AS d FROM valuation_snapshot "
                "ORDER BY snapshot_date, account_id"
            )
        ]

    def record(self, snapshot_id: int) -> dict[str, Any]:
        """A stored snapshot, its prices and its flows, as :meth:`record_of` renders one.

        Compared with :meth:`record_of` of a snapshot built afresh, so both are
        read and written through the same column lists and the same text
        conversion as :meth:`save_snapshot`, and cannot drift from it.
        """
        row = self.con.execute(
            f"SELECT {', '.join(_SNAPSHOT_FIELDS)} FROM valuation_snapshot "  # noqa: S608 -- columns from _SNAPSHOT_FIELDS
            "WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchone()
        prices = self.con.execute(
            f"SELECT {', '.join(_PRICE_FIELDS)} FROM valuation_snapshot_price "  # noqa: S608 -- columns from _PRICE_FIELDS
            "WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchall()
        flows = self.con.execute(
            f"SELECT {', '.join(_FLOW_FIELDS)} FROM snapshot_flow "  # noqa: S608 -- columns from _FLOW_FIELDS
            "WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchall()
        return _record(tuple(row), [tuple(p) for p in prices], [tuple(f) for f in flows])

    @staticmethod
    def record_of(snapshot: ValuationSnapshot) -> dict[str, Any]:
        """*snapshot* as :meth:`save_snapshot` would store it, in :meth:`record`'s form."""
        return _record(
            _snapshot_values(snapshot),
            [_price_values(entry) for entry in snapshot.prices],
            [_flow_values(flow) for flow in snapshot.flows],
        )

    def recorded_prices(self, snapshot_id: int) -> list[SnapshotPrice]:
        """The prices a stored snapshot consumed, as it recorded them."""
        return [
            SnapshotPrice(
                instrument_id=int(row["instrument_id"]),
                price=mappers.to_decimal(row["price"]),
                quantity=mappers.to_decimal(row["quantity"]),
                market_value=mappers.to_decimal(row["market_value"]),
                source=str(row["source"]),
                as_of=mappers.to_datetime(row["as_of"]),
                valuation_level=int(row["valuation_level"]),
                is_estimate=mappers.to_bool(row["is_estimate"]),
                staleness_days=int(row["staleness_days"]),
                price_id=None if row["price_id"] is None else int(row["price_id"]),
            )
            for row in self.con.execute(
                "SELECT * FROM valuation_snapshot_price WHERE snapshot_id = ? "
                "ORDER BY instrument_id",
                (snapshot_id,),
            )
        ]

    def superseded_prices(self) -> list[tuple[int, date, str, str, str]]:
        """Recorded prices their price row no longer agrees with.

        ``(account_id, snapshot_date, symbol, recorded, current)``, where the
        last two describe the price, its estimate flag and its hierarchy level
        -- the three things a snapshot's figures depend on. ``as_of`` is left
        out on purpose: reloading the same price restamps it, and that changes
        no figure (PORT-GIPS-A09).
        """
        return [
            (
                int(row["account_id"]),
                date.fromisoformat(row["snapshot_date"]),
                str(row["symbol"]),
                _price_label(row["kept_price"], row["kept_estimate"], row["kept_level"]),
                _price_label(row["now_price"], row["now_estimate"], row["now_level"]),
            )
            for row in self.con.execute(
                "SELECT s.account_id, s.snapshot_date, i.symbol, "
                "k.price AS kept_price, k.is_estimate AS kept_estimate, "
                "k.valuation_level AS kept_level, p.price AS now_price, "
                "p.is_estimate AS now_estimate, p.valuation_level AS now_level "
                "FROM valuation_snapshot_price k "
                "JOIN valuation_snapshot s USING (snapshot_id) "
                "JOIN price p ON p.price_id = k.price_id "
                "JOIN instrument i ON i.instrument_id = k.instrument_id "
                "WHERE p.price <> k.price OR p.is_estimate <> k.is_estimate "
                "OR p.valuation_level <> k.valuation_level "
                "ORDER BY s.snapshot_date, s.account_id, i.symbol"
            )
        ]

    def series(
        self, account_ids: Sequence[int], first: date, last: date
    ) -> dict[tuple[int, date], ValuationSnapshot]:
        """Stored snapshots of *account_ids* from *first* to *last*, whole.

        Each with the prices it recorded and its flows at both levels: what a
        return is computed from (ADR 0040 §2), read exactly as stored.
        """
        if not account_ids:
            return {}
        marks = ", ".join("?" for _ in account_ids)
        found: dict[tuple[int, date], ValuationSnapshot] = {}
        for row in self.con.execute(
            f"SELECT * FROM valuation_snapshot WHERE account_id IN ({marks}) "  # noqa: S608 -- placeholders only
            "AND snapshot_date BETWEEN ? AND ? ORDER BY snapshot_date, account_id",
            (*account_ids, first.isoformat(), last.isoformat()),
        ).fetchall():
            snapshot_id = int(row["snapshot_id"])
            flows = tuple(
                mappers.to_cash_flow(flow)
                for flow in self.con.execute(
                    "SELECT * FROM snapshot_flow WHERE snapshot_id = ? ORDER BY flow_id",
                    (snapshot_id,),
                )
            )
            snapshot = mappers.to_snapshot(
                row, prices=tuple(self.recorded_prices(snapshot_id)), flows=flows
            )
            found[(snapshot.account_id, snapshot.snapshot_date)] = snapshot
        return found

    def snapshot(self, account_id: int, on: date) -> sqlite3.Row | None:
        row = self.con.execute(
            "SELECT * FROM valuation_snapshot WHERE account_id = ? AND snapshot_date = ?",
            (account_id, on.isoformat()),
        ).fetchone()
        return cast("sqlite3.Row | None", row)

    def latest_snapshot_date(self, account_id: int) -> date | None:
        row = self.con.execute(
            "SELECT MAX(snapshot_date) AS d FROM valuation_snapshot WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        return None if row["d"] is None else date.fromisoformat(str(row["d"]))


# ── policy and benchmarks ────────────────────────────────────────────────────


class PolicyRepository(_Repository):
    def add(self, policy: ReturnPolicy) -> int:
        cursor = self.con.execute(
            "INSERT INTO return_policy (effective_from, large_flow_basis, "
            "large_flow_value, significant_flow_basis, significant_flow_value, "
            "materiality_return_bps, materiality_value, risk_measure_basis, note, "
            "created_at, corrects_policy_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                policy.effective_from.isoformat(),
                policy.large_flow_basis,
                to_text(policy.large_flow_value),
                policy.significant_flow_basis,
                _text(policy.significant_flow_value),
                _text(policy.materiality_return_bps),
                _text(policy.materiality_value),
                policy.risk_measure_basis,
                policy.note,
                self.clock.stamp(),
                policy.corrects_policy_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    #: A policy another one corrects (ADR 0025) is kept and never read.
    _CURRENT: ClassVar[str] = (
        "NOT EXISTS (SELECT 1 FROM return_policy c WHERE c.corrects_policy_id = p.policy_id)"
    )

    def in_force(self, on: date) -> ReturnPolicy | None:
        """The policy effective on *on*, or None.

        Returning None rather than a default is the point: `pt` turns the None
        into ``PT-E-GIPS-NO-FLOW-POLICY`` at the boundary, because
        ``PORT-GIPS-B03`` makes a missing definition an error and not a zero.
        """
        row = self.con.execute(
            f"SELECT * FROM return_policy p WHERE effective_from <= ? AND {self._CURRENT} "  # noqa: S608 -- a class constant; values are bound
            "ORDER BY effective_from DESC LIMIT 1",
            (on.isoformat(),),
        ).fetchone()
        return None if row is None else mappers.to_return_policy(row)

    def all(self, *, include_corrected: bool = False) -> list[ReturnPolicy]:
        """Every policy by date: the ones in force, unless told otherwise."""
        where = "" if include_corrected else f" WHERE {self._CURRENT}"
        return [
            mappers.to_return_policy(r)
            for r in self.con.execute(
                f"SELECT * FROM return_policy p{where} ORDER BY effective_from, policy_id"  # noqa: S608 -- a class constant; values are bound
            )
        ]


class AllocationRepository(_Repository):
    """Asset classes, classifications and allocation policies. ADR 0048.

    Rows are written once and never edited; a correction is a new row on the
    same date that names the one it replaces (ADR 0025 decision 5), and every
    read takes the row nothing corrects. Weights are stored as canonical
    decimal text and summed by the caller in ``Decimal``.
    """

    # ── classes ──────────────────────────────────────────────────────────────

    def add_class(self, name: str, description: str) -> int:
        cursor = self.con.execute(
            "INSERT INTO asset_class (name, description, is_builtin, created_at) "
            "VALUES (?, ?, 0, ?)",
            (name, description, self.clock.stamp()),
        )
        return int(cursor.lastrowid or 0)

    def classes(self) -> list[AssetClass]:
        """Every class, `cash` first, then by name."""
        return [
            AssetClass(
                class_id=int(r["class_id"]),
                name=str(r["name"]),
                description=str(r["description"]),
                is_builtin=bool(r["is_builtin"]),
            )
            for r in self.con.execute(
                "SELECT * FROM asset_class ORDER BY is_builtin DESC, name"
            )
        ]

    def class_ids(self) -> dict[str, int]:
        return {
            str(r["name"]): int(r["class_id"])
            for r in self.con.execute("SELECT class_id, name FROM asset_class")
        }

    # ── classifications ──────────────────────────────────────────────────────

    _CURRENT_CLASSIFICATION: ClassVar[str] = (
        "NOT EXISTS (SELECT 1 FROM classification x "
        "WHERE x.corrects_classification_id = c.classification_id)"
    )

    def add_classification(self, classification: Classification) -> int:
        ids = self.class_ids()
        cursor = self.con.execute(
            "INSERT INTO classification (instrument_id, effective_from, note, created_at, "
            "corrects_classification_id) VALUES (?, ?, ?, ?, ?)",
            (
                classification.instrument_id,
                classification.effective_from.isoformat(),
                classification.note,
                self.clock.stamp(),
                classification.corrects_classification_id,
            ),
        )
        row_id = int(cursor.lastrowid or 0)
        for share in classification.shares:
            self.con.execute(
                "INSERT INTO classification_part (classification_id, class_id, weight) "
                "VALUES (?, ?, ?)",
                (row_id, ids[share.asset_class], to_text(share.weight)),
            )
        return row_id

    def _shares(self, classification_id: int) -> tuple[ClassShare, ...]:
        return tuple(
            ClassShare(asset_class=str(r["name"]), weight=mappers.to_decimal(r["weight"]))
            for r in self.con.execute(
                "SELECT a.name, p.weight FROM classification_part p "
                "JOIN asset_class a USING (class_id) WHERE p.classification_id = ? "
                "ORDER BY a.name",
                (classification_id,),
            )
        )

    def _classification(self, row: sqlite3.Row) -> Classification:
        return Classification(
            classification_id=int(row["classification_id"]),
            instrument_id=int(row["instrument_id"]),
            effective_from=mappers.to_date(row["effective_from"]),
            shares=self._shares(int(row["classification_id"])),
            note=row["note"],
            corrects_classification_id=row["corrects_classification_id"],
        )

    def classification_in_force(self, instrument_id: int, on: date) -> Classification | None:
        """The classification of *instrument_id* in force on *on*, or None."""
        row = self.con.execute(
            "SELECT * FROM classification c WHERE instrument_id = ? AND effective_from <= ? "  # noqa: S608 -- a class constant; values are bound
            f"AND {self._CURRENT_CLASSIFICATION} ORDER BY effective_from DESC LIMIT 1",
            (instrument_id, on.isoformat()),
        ).fetchone()
        return None if row is None else self._classification(row)

    def classifications(
        self, *, instrument_id: int | None = None, include_corrected: bool = False
    ) -> list[Classification]:
        """By instrument, then date: the ones read, unless told otherwise."""
        where = [] if include_corrected else [self._CURRENT_CLASSIFICATION]
        bound: list[object] = []
        if instrument_id is not None:
            where.append("instrument_id = ?")
            bound.append(instrument_id)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        return [
            self._classification(r)
            for r in self.con.execute(
                f"SELECT * FROM classification c{clause} "  # noqa: S608 -- class constants; values are bound
                "ORDER BY instrument_id, effective_from, classification_id",
                bound,
            )
        ]

    # ── policies ─────────────────────────────────────────────────────────────

    _CURRENT_POLICY: ClassVar[str] = (
        "NOT EXISTS (SELECT 1 FROM allocation_policy x "
        "WHERE x.corrects_policy_id = p.policy_id)"
    )

    def add_policy(self, policy: AllocationPolicy) -> int:
        ids = self.class_ids()
        cursor = self.con.execute(
            "INSERT INTO allocation_policy (effective_from, note, created_at, "
            "corrects_policy_id) VALUES (?, ?, ?, ?)",
            (
                policy.effective_from.isoformat(),
                policy.note,
                self.clock.stamp(),
                policy.corrects_policy_id,
            ),
        )
        row_id = int(cursor.lastrowid or 0)
        for target in policy.targets:
            self.con.execute(
                "INSERT INTO allocation_target (policy_id, class_id, target, band) "
                "VALUES (?, ?, ?, ?)",
                (row_id, ids[target.asset_class], to_text(target.target), to_text(target.band)),
            )
        return row_id

    def _policy(self, row: sqlite3.Row) -> AllocationPolicy:
        targets = tuple(
            Target(
                asset_class=str(r["name"]),
                target=mappers.to_decimal(r["target"]),
                band=mappers.to_decimal(r["band"]),
            )
            for r in self.con.execute(
                "SELECT a.name, t.target, t.band FROM allocation_target t "
                "JOIN asset_class a USING (class_id) WHERE t.policy_id = ? "
                "ORDER BY a.is_builtin DESC, a.name",
                (int(row["policy_id"]),),
            )
        )
        return AllocationPolicy(
            policy_id=int(row["policy_id"]),
            effective_from=mappers.to_date(row["effective_from"]),
            targets=targets,
            note=row["note"],
            corrects_policy_id=row["corrects_policy_id"],
        )

    def policy_in_force(self, on: date) -> AllocationPolicy | None:
        """The policy in force on *on*, or None: a missing policy is the
        caller's error to raise (PT-E-ALLOCATION-NO-POLICY), never a zero."""
        row = self.con.execute(
            "SELECT * FROM allocation_policy p WHERE effective_from <= ? "  # noqa: S608 -- a class constant; values are bound
            f"AND {self._CURRENT_POLICY} ORDER BY effective_from DESC LIMIT 1",
            (on.isoformat(),),
        ).fetchone()
        return None if row is None else self._policy(row)

    def policies(self, *, include_corrected: bool = False) -> list[AllocationPolicy]:
        where = "" if include_corrected else f" WHERE {self._CURRENT_POLICY}"
        return [
            self._policy(r)
            for r in self.con.execute(
                f"SELECT * FROM allocation_policy p{where} ORDER BY effective_from, policy_id"  # noqa: S608 -- a class constant
            )
        ]


#: An assignment no later row corrects: the one in force on its date (ADR 0056).
_LIVE_ASSIGNMENT: Final = (
    "NOT EXISTS (SELECT 1 FROM portfolio_benchmark c WHERE c.corrects_id = pb.id)"
)


class BenchmarkRepository(_Repository):
    def add(self, benchmark: Benchmark) -> int:
        cursor = self.con.execute(
            "INSERT INTO benchmark (name, description, return_type, periodicity, "
            "is_net_of_withholding, rebalance_rule, is_blend, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                benchmark.name,
                benchmark.description,
                str(benchmark.return_type),
                benchmark.periodicity,
                (
                    None
                    if benchmark.is_net_of_withholding is None
                    else int(benchmark.is_net_of_withholding)
                ),
                benchmark.rebalance_rule,
                int(benchmark.is_blend),
                benchmark.source,
                self.clock.stamp(),
            ),
        )
        return int(cursor.lastrowid or 0)

    def by_name(self, name: str) -> Benchmark | None:
        row = self.con.execute("SELECT * FROM benchmark WHERE name = ?", (name,)).fetchone()
        return None if row is None else mappers.to_benchmark(row)

    def all(self) -> list[Benchmark]:
        return [
            mappers.to_benchmark(r)
            for r in self.con.execute("SELECT * FROM benchmark ORDER BY name")
        ]

    def assign(
        self,
        benchmark_id: int,
        effective_from: date,
        *,
        change_type: str,
        change_reason: str,
        corrects_id: int | None = None,
    ) -> int:
        """Make *benchmark_id* the portfolio's benchmark from *effective_from* (G04).

        With *corrects_id*, it replaces that assignment, of the same date, which
        is kept and no longer read (ADR 0056).
        """
        cursor = self.con.execute(
            "INSERT INTO portfolio_benchmark (benchmark_id, effective_from, change_type, "
            "change_reason, created_at, corrects_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                benchmark_id,
                effective_from.isoformat(),
                change_type,
                change_reason,
                self.clock.stamp(),
                corrects_id,
            ),
        )
        return int(cursor.lastrowid or 0)

    def levels(self, benchmark_id: int) -> dict[date, tuple[Decimal, str]]:
        """A benchmark's levels by date, each with its source."""
        return {
            date.fromisoformat(r["level_date"]): (
                mappers.to_decimal(r["level"]),
                str(r["source"]),
            )
            for r in self.con.execute(
                "SELECT level_date, level, source FROM benchmark_level WHERE benchmark_id = ? "
                "ORDER BY level_date",
                (benchmark_id,),
            )
        }

    def put_level(
        self, benchmark_id: int, on: date, level: Decimal, *, source: str, replace: bool = False
    ) -> None:
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        self.con.execute(
            f"{verb} INTO benchmark_level (benchmark_id, level_date, level, source, as_of) "
            "VALUES (?, ?, ?, ?, ?)",
            (benchmark_id, on.isoformat(), to_text(level), source, self.clock.stamp()),
        )

    def log_level_restatement(
        self,
        benchmark_id: int,
        on: date,
        old: tuple[Decimal, str],
        new: tuple[Decimal, str],
        reason: str,
    ) -> None:
        self.con.execute(
            "INSERT INTO benchmark_level_restatement (benchmark_id, level_date, old_level, "
            "new_level, old_source, new_source, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                benchmark_id,
                on.isoformat(),
                to_text(old[0]),
                to_text(new[0]),
                old[1],
                new[1],
                reason,
                self.clock.stamp(),
            ),
        )

    def level_restatements(self, benchmark_id: int) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.con.execute(
                "SELECT * FROM benchmark_level_restatement WHERE benchmark_id = ? "
                "ORDER BY restatement_id",
                (benchmark_id,),
            )
        ]

    def composition(self, benchmark_id: int) -> dict[date, dict[str, Decimal]]:
        """Each date's weights, by constituent."""
        found: dict[date, dict[str, Decimal]] = {}
        for r in self.con.execute(
            "SELECT as_of, constituent, weight FROM benchmark_composition "
            "WHERE benchmark_id = ? ORDER BY as_of, constituent",
            (benchmark_id,),
        ):
            found.setdefault(date.fromisoformat(r["as_of"]), {})[str(r["constituent"])] = (
                mappers.to_decimal(r["weight"])
            )
        return found

    def put_composition(
        self, benchmark_id: int, on: date, weights: dict[str, Decimal], *, source: str
    ) -> None:
        """Replace one date's weights."""
        self.con.execute(
            "DELETE FROM benchmark_composition WHERE benchmark_id = ? AND as_of = ?",
            (benchmark_id, on.isoformat()),
        )
        self.con.executemany(
            "INSERT INTO benchmark_composition (benchmark_id, as_of, constituent, weight, "
            "source) VALUES (?, ?, ?, ?, ?)",
            [
                (benchmark_id, on.isoformat(), name, to_text(weight), source)
                for name, weight in sorted(weights.items())
            ],
        )

    def assignment_rows(self, *, include_corrected: bool = False) -> list[dict[str, Any]]:
        """Every assignment row in force, with when it was recorded (for G04's timing).

        With *include_corrected*, the rows a later one replaced too (ADR 0056),
        each with ``corrected_by``, the id of the row that replaced it.
        """
        where = "" if include_corrected else f" WHERE {_LIVE_ASSIGNMENT}"
        return [
            dict(r)
            for r in self.con.execute(
                "SELECT pb.*, b.name, (SELECT c.id FROM portfolio_benchmark c "  # noqa: S608 -- fixed clauses only
                "WHERE c.corrects_id = pb.id) AS corrected_by "
                "FROM portfolio_benchmark pb JOIN benchmark b USING (benchmark_id)"
                + where
                + " ORDER BY pb.effective_from, pb.id"
            )
        ]

    def assign_risk_free(self, benchmark_id: int, effective_from: date, *, reason: str) -> int:
        """Make *benchmark_id*'s levels the risk-free rate from *effective_from* (ADR 0051)."""
        cursor = self.con.execute(
            "INSERT INTO risk_free_assignment (benchmark_id, effective_from, reason, "
            "created_at) VALUES (?, ?, ?, ?)",
            (benchmark_id, effective_from.isoformat(), reason, self.clock.stamp()),
        )
        return int(cursor.lastrowid or 0)

    def risk_free_assignments(self) -> list[tuple[date, Benchmark, str]]:
        """Every risk-free assignment: its date, the series and the reason, by date."""
        return [
            (
                date.fromisoformat(r["effective_from"]),
                mappers.to_benchmark(r),
                str(r["reason"]),
            )
            for r in self.con.execute(
                "SELECT rf.effective_from, rf.reason, b.* FROM risk_free_assignment rf "
                "JOIN benchmark b USING (benchmark_id) ORDER BY rf.effective_from"
            )
        ]

    def assignments(self) -> list[tuple[date, Benchmark, str, str, int]]:
        """Every assignment in force: date, benchmark, change type, reason and row id.

        A row a later one corrects is not in force (ADR 0056).
        """
        return [
            (
                date.fromisoformat(r["effective_from"]),
                mappers.to_benchmark(r),
                str(r["change_type"]),
                str(r["change_reason"]),
                int(r["assignment_id"]),
            )
            for r in self.con.execute(
                "SELECT pb.effective_from, pb.change_type, pb.change_reason, "  # noqa: S608 -- fixed clauses only
                "pb.id AS assignment_id, b.* "
                "FROM portfolio_benchmark pb JOIN benchmark b USING (benchmark_id) "
                f"WHERE {_LIVE_ASSIGNMENT} ORDER BY pb.effective_from, pb.id"
            )
        ]


# ── what an old designation means ───────────────────────────────────────────


class DesignationRepository(_Repository):
    """`lot_designation`: the meaning of a designation written before schema 10.

    ADR 0036. Reference state: written by `pt migrate`, `pt import` and the
    owner's decision, never by a rebuild. A row is decided once; the schema's
    triggers refuse any other change and every delete.
    """

    def record(self, designation: LotDesignation) -> None:
        self.con.execute(
            "INSERT INTO lot_designation (txn_id, as_written, as_read, lot_selection, "
            "status, note, created_at, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                designation.txn_id,
                designation.as_written,
                designation.as_read,
                designation.lot_selection,
                str(designation.status),
                designation.note,
                designation.created_at or self.clock.stamp(),
                designation.decided_at,
            ),
        )

    def get(self, txn_id: int) -> LotDesignation | None:
        row = self.con.execute(
            "SELECT * FROM lot_designation WHERE txn_id = ?", (txn_id,)
        ).fetchone()
        return None if row is None else mappers.to_lot_designation(row)

    def all(self, *, pending_only: bool = False) -> list[LotDesignation]:
        sql = "SELECT * FROM lot_designation"
        if pending_only:
            sql += " WHERE status = 'pending'"
        sql += " ORDER BY txn_id"
        return [mappers.to_lot_designation(r) for r in self.con.execute(sql)]

    def decide(self, txn_id: int, status: str, lot_selection: str, note: str) -> None:
        """Decide a pending row, once. The trigger refuses anything else."""
        self.con.execute(
            "UPDATE lot_designation SET status = ?, lot_selection = ?, note = ?, "
            "decided_at = ? WHERE txn_id = ?",
            (status, lot_selection, note, self.clock.stamp(), txn_id),
        )


# ── the bundle ───────────────────────────────────────────────────────────────


class Repositories:
    """Every repository over one connection.

    Services take this rather than a connection, which keeps them free of SQL
    and makes them testable with a fake bundle.

    *clock* is what every row written through the bundle is stamped with
    (ADR 0035). It defaults to the wall clock. A writer that is handed a
    :class:`~portable_core.clock.FixedClock` writes the same bytes on every
    run, which is how the generated fixture stays byte-identical. A service
    that stamps a row it builds itself reads ``repos.clock`` for the same
    reason.
    """

    def __init__(self, con: sqlite3.Connection, *, clock: Clock = SYSTEM_CLOCK) -> None:
        self.con = con
        self.clock = clock
        self.meta = MetaRepository(con, clock)
        self.accounts = AccountRepository(con, clock)
        self.instruments = InstrumentRepository(con, clock)
        self.prices = PriceRepository(con, clock)
        self.corporate_actions = CorporateActionRepository(con, clock)
        self.transactions = TransactionRepository(con, clock)
        self.positions = PositionRepository(con, clock)
        self.lots = LotRepository(con, clock)
        self.valuations = ValuationRepository(con, clock)
        self.policies = PolicyRepository(con, clock)
        self.benchmarks = BenchmarkRepository(con, clock)
        self.statements = StatementRepository(con, clock)
        self.designations = DesignationRepository(con, clock)
        self.wash_sales = WashSaleRepository(con, clock)
        self.equivalences = EquivalenceRepository(con, clock)
        self.allocation = AllocationRepository(con, clock)

    def state_token(self) -> tuple[int, int]:
        """:func:`~portable_core.persistence.connection.state_token` of this bundle's file."""
        return connection.state_token(self.con)

    #: Derived tables, with the column ordering that makes a digest of them
    #: stable, and the surrogate key to exclude from it. Surrogate ids are
    #: re-assigned by a rebuild -- the CONTENT must match, not the rowids
    #: (ADR 0010).
    DERIVED_DIGEST_TABLES: ClassVar[dict[str, tuple[str, str]]] = {
        "position": ("account_id, opened_date, strategy_type, status", "position_id"),
        "position_leg": ("instrument_id, role, opened_date", "leg_id"),
        "lot": ("account_id, instrument_id, open_date, original_quantity, lot_key", "lot_id"),
        "lot_basis_adjustment": ("lot_id, adjustment_date, reason", "adjustment_id"),
        "lot_disposition": (
            "account_id, instrument_id, disposition_date, quantity",
            "disposition_id",
        ),
        "realized_gain": ("account_id, disposition_date, gain", "realized_gain_id"),
        "wash_sale": (
            "txn_id, sold_lot_key, replacement_lot_key, status",
            "wash_sale_id",
        ),
        "cash_balance": ("account_id, currency", ""),
    }

    #: Foreign keys the digest resolves to a natural key rather than dropping.
    #:
    #: Excluding them was the original behaviour and it left the digest blind to
    #: the relationships that give a derived row its meaning: a lot's quantity
    #: and basis were hashed, and *which instrument it belonged to* was not
    #: (ADR 0016). The surrogate itself cannot be hashed -- a rebuild may
    #: reassign it -- but the thing it points at is exactly what must be.
    #:
    #: The referenced tables are CONFIG and REFERENCE under ADR 0010's
    #: partition, so a rebuild never touches them and their natural keys are
    #: stable across one.
    _NATURAL_KEY_SQL: ClassVar[dict[str, str]] = {
        "account_id": "SELECT name FROM account WHERE account.account_id = {t}.account_id",
        "instrument_id": (
            "SELECT symbol FROM instrument WHERE instrument.instrument_id = {t}.instrument_id"
        ),
    }

    #: Surrogate ids a rebuild does NOT reassign, so they may be hashed as they
    #: stand. The ledger is never rebuilt (ADR 0010), which makes a transaction
    #: id a stable identifier and the one meaningful link from a disposition
    #: back to the entry that caused it.
    _STABLE_ID_COLUMNS: ClassVar[frozenset[str]] = frozenset({"txn_id"})

    def derived_rows(self, table: str) -> tuple[list[str], list[tuple[str | None, ...]]]:
        """Content columns and rows of one derived table, in digest order.

        Returns ``(columns, rows)`` with every value stringified, so the caller
        can hash them without knowing anything about SQLite.

        Three kinds of column, per :data:`DERIVED_DIGEST_TABLES`,
        :data:`_NATURAL_KEY_SQL` and :data:`_STABLE_ID_COLUMNS`: a surrogate key
        a rebuild may reassign is excluded; a foreign key with a natural key
        behind it is resolved to that; everything else is hashed as it stands.

        Values are read **positionally**, so the resolved columns may be aliased
        without an alias shadowing a real column in the ``ORDER BY``.
        """
        if table not in self.DERIVED_DIGEST_TABLES:
            raise ValidationError(
                f"{table!r} is not a derived table",
                code="PT-E-USAGE",
                known=sorted(self.DERIVED_DIGEST_TABLES),
            )
        ordering, id_column = self.DERIVED_DIGEST_TABLES[table]

        columns: list[str] = []
        selected: list[str] = []
        for info in self.con.execute(f'PRAGMA table_info("{table}")'):
            name = str(info["name"])
            if name == id_column:
                continue
            if name in self._NATURAL_KEY_SQL:
                columns.append(name)
                inner = self._NATURAL_KEY_SQL[name].format(t=f'"{table}"')
                selected.append(f'({inner}) AS "{name}__key"')
            elif name.endswith("_id") and name not in self._STABLE_ID_COLUMNS:
                continue
            else:
                columns.append(name)
                selected.append(f'"{name}"')

        if not columns:
            return [], []
        rows = [
            tuple(None if value is None else str(value) for value in row)
            for row in self.con.execute(
                f"SELECT {', '.join(selected)} FROM {table} ORDER BY {ordering}"  # noqa: S608 -- table and columns come from DERIVED_DIGEST_TABLES
            )
        ]
        return columns, rows

    #: Tables `pt export` dumps, in dependency order so that `pt import` can
    #: insert them straight through without deferring foreign keys.
    #:
    #: Derived tables are deliberately absent: they are reproducible from the
    #: ledger, carrying them would double the file size, and a round-trip that
    #: included them could hide a replay bug rather than expose one (ADR 0010).
    EXPORTABLE_TABLES: ClassVar[tuple[str, ...]] = (
        "meta",
        "meta_change_log",
        "account",
        "tax_rate_schedule",
        "instrument",
        "instrument_symbol_history",
        "instrument_option",
        "instrument_bond",
        "instrument_equivalence",
        # ADR 0048: the owner's classes, and what they say of each instrument.
        "asset_class",
        "classification",
        "classification_part",
        "price",
        "statement_position",
        "price_acceptance",
        "corporate_action",
        "benchmark",
        "benchmark_component",
        "benchmark_level",
        # ADR 0050: an index benchmark's composition, and its restated levels.
        "benchmark_composition",
        "benchmark_level_restatement",
        "portfolio_benchmark",
        # ADR 0051: which index is the risk-free rate.
        "risk_free_assignment",
        # ADR 0053: which income is exempt from federal or state tax.
        "instrument_tax_character",
        # ADR 0055: the share of an instrument's dividends taxed as qualified.
        "instrument_dividend_character",
        "return_policy",
        "allocation_policy",
        "allocation_target",
        "portfolio_event",
        "settings",
        "report_issue",
        "transaction",
        # After the ledger: each row names the ledger row it gives a meaning.
        "lot_designation",
    )

    def table_names(self) -> list[str]:
        """Every table the schema has made, by name, sorted."""
        return sorted(
            str(row[0])
            for row in self.con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        )

    def row_count(self, table: str) -> int:
        """How many rows *table* holds; a table the schema has not made is refused."""
        if table not in self.table_names():
            raise ValidationError(f"{table!r} is not a table", code="PT-E-USAGE")
        (count,) = self.con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()  # noqa: S608 -- table checked against sqlite_master
        return int(count)

    def copy_rows_from(self, source: Repositories, table: str) -> int:
        """Copy every row of *table* from *source* into this file, ids and all.

        For `pt clone` (ADR 0057). Values pass through as SQLite stored them,
        never through Python's numbers, so a decimal ``TEXT`` stays the text
        it was. The two files must be at one schema version, which the caller
        checks: columns are named from this file's table and read by those
        names from the source's.
        """
        if table not in self.table_names():
            raise ValidationError(f"{table!r} is not a table", code="PT-E-USAGE")
        columns = [str(r["name"]) for r in self.con.execute(f'PRAGMA table_info("{table}")')]
        keys = [
            str(r["name"])
            for r in self.con.execute(f'PRAGMA table_info("{table}")')
            if int(r["pk"]) > 0
        ]
        selected = ", ".join(f'"{c}"' for c in columns)
        ordering = ", ".join(f'"{k}"' for k in keys) if keys else selected
        placeholders = ", ".join("?" for _ in columns)
        rows = source.con.execute(
            f'SELECT {selected} FROM "{table}" ORDER BY {ordering}'  # noqa: S608 -- table checked against sqlite_master, columns from PRAGMA
        ).fetchall()
        self.con.executemany(
            f'INSERT INTO "{table}" ({selected}) VALUES ({placeholders})',  # noqa: S608 -- as above
            [tuple(row) for row in rows],
        )
        return len(rows)

    def export_table(self, table: str) -> list[dict[str, Any]]:
        """Every row of one exportable table, as JSON-ready values.

        Ordered by primary key so that two exports of the same portfolio are
        byte-identical -- which is what makes the export/import/export
        round-trip test meaningful rather than merely plausible.

        Values are stringified rather than typed: money is already canonical
        decimal text, and passing it through a JSON number would be the one
        conversion ADR 0005 exists to prevent.
        """
        if table not in self.EXPORTABLE_TABLES:
            raise ValidationError(
                f"{table!r} is not an exportable table",
                code="PT-E-USAGE",
                known=list(self.EXPORTABLE_TABLES),
            )
        columns = [
            str(row["name"]) for row in self.con.execute(f'PRAGMA table_info("{table}")')
        ]
        keys = [
            str(row["name"])
            for row in self.con.execute(f'PRAGMA table_info("{table}")')
            if int(row["pk"]) > 0
        ]
        ordering = (
            ", ".join(f'"{k}"' for k in keys) if keys else ", ".join(f'"{c}"' for c in columns)
        )
        selected = ", ".join(f'"{c}"' for c in columns)
        return [
            {c: (None if row[c] is None else str(row[c])) for c in columns}
            for row in self.con.execute(
                f'SELECT {selected} FROM "{table}" ORDER BY {ordering}'  # noqa: S608 -- table from EXPORTABLE_TABLES, columns from PRAGMA
            )
        ]

    def import_tables(self, payload: dict[str, Any]) -> dict[str, int]:
        """Insert an export payload, in dependency order.

        The ledger's append-only triggers reject UPDATE and DELETE but not
        INSERT, so a ledger imports normally -- which is the right behaviour:
        importing is appending history, not editing it.

        Raises:
            ValidationError: when the payload's ledger carries two rows in one
                account with the same ``external_ref``. Checked before the first
                insert so the target file is left empty rather than half
                written -- the same collision the unique index enforces, caught
                where the message can name the rows.
        """
        self._refuse_duplicate_refs(payload.get("transaction") or [])

        counts: dict[str, int] = {}
        for table in self.EXPORTABLE_TABLES:
            rows = payload.get(table) or []
            if not rows:
                counts[table] = 0
                continue
            columns = list(rows[0])
            placeholders = ", ".join("?" for _ in columns)
            selected = ", ".join(f'"{c}"' for c in columns)
            statement = f'INSERT OR REPLACE INTO "{table}" ({selected}) VALUES ({placeholders})'  # noqa: S608 -- table from EXPORTABLE_TABLES, columns from the payload's own header
            for row in rows:
                self.con.execute(statement, [row.get(c) for c in columns])
            counts[table] = len(rows)
        return counts

    @staticmethod
    def _refuse_duplicate_refs(rows: list[dict[str, Any]]) -> None:
        """Refuse an export whose ledger could not be re-inserted.

        `pt import` builds a fresh file at the current schema, so the unique
        index exists from the first row. Without this the failure arrives
        part-way through the inserts, against a file that already exists on
        disk and is missing most of its history.
        """
        seen: dict[tuple[Any, Any], list[Any]] = {}
        for row in rows:
            ref = row.get("external_ref")
            if ref is None:
                continue
            seen.setdefault((row.get("account_id"), ref), []).append(row.get("txn_id"))

        collisions = {key: ids for key, ids in seen.items() if len(ids) > 1}
        if not collisions:
            return
        raise ValidationError(
            f"the export's ledger carries {len(collisions)} duplicated external "
            "reference(s); it cannot be imported",
            code=E_DUPLICATE_REF,
            remedy=(
                "Two rows in one account cannot claim the same external reference. "
                "Correct them in the source portfolio and export again."
            ),
            duplicates=[
                f"account {account} reference {ref!r}: transactions "
                f"{', '.join(str(i) for i in ids)}"
                for (account, ref), ids in sorted(collisions.items(), key=lambda kv: str(kv[0]))
            ],
        )

    def clear_derived(self) -> None:
        """Drop every derived table. The first half of `pt rebuild` (ADR 0010).

        The order matters only for foreign keys; the list itself is the
        authoritative statement of what "derived" means, and adding derived
        state without adding it here is the bug ADR 0010 exists to prevent.

        Valuation snapshots are not here. They are derived from the ledger
        *and* the prices they recorded, which a replay of the ledger cannot
        reproduce; they are kept, removed by the ledger writes that make them
        stale, and checked by `pt validate` (ADR 0024).
        """
        for table in (
            "wash_sale",
            "realized_gain",
            "lot_disposition",
            "lot_basis_adjustment",
            "lot",
            "position_leg",
            "position",
            "cash_balance",
        ):
            self.con.execute(f"DELETE FROM {table}")  # noqa: S608 -- fixed literal list
