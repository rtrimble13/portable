"""A `.bmk` with three years of history, for `risky`'s tests (ADR 0067).

The committed sample indexes cover eleven months, fewer than the 24 any
volatility is estimated from (ADR 0067 §7). This one is built for the tests:
the sample portfolio's five holdings, by symbol, each a seeded random walk of
closes from 2022-12-30 to 2025-12-31 with a quarterly dividend on one of
them, custom-weighted so it is also a book. Seeded, so every build is the
same file.
"""

from __future__ import annotations

import random
import tempfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import portable_core.schema.bmk as bmk_schema
from portable_core.clock import FixedClock
from portable_core.domain.index import (
    IndexMeta,
    Member,
    RebalanceRule,
    SecurityType,
    SyntheticSecurity,
    Weighting,
)
from portable_core.domain.models import Price
from portable_core.persistence.connection import open_index, open_portfolio, transaction
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.providers import FileProvider
from portable_core.services import index_definition, index_inputs

__all__ = ["BASE", "LAST", "NAME", "WEIGHTS", "build", "price_portfolio"]

D = Decimal
BASE = date(2022, 12, 30)
LAST = date(2025, 12, 31)
NAME = "Risky test history, custom weights"

#: The sample portfolio's holdings, by symbol: (first close, daily drift, daily spread).
STOCKS = {
    "AAPL": ("150.00", 0.0006, 0.018),
    "ACME": ("25.00", 0.0003, 0.025),
    "NEWCO": ("12.00", 0.0002, 0.030),
    "T-4.25-2030": ("98.00", 0.0000, 0.003),
    "VTI": ("200.00", 0.0004, 0.011),
}
WEIGHTS = {
    "AAPL": D("0.30"),
    "ACME": D("0.10"),
    "NEWCO": D("0.05"),
    "T-4.25-2030": D("0.15"),
    "VTI": D("0.40"),
}
DIVIDENDS = {"VTI": D("0.90")}


def _sessions() -> list[date]:
    days, on = [], BASE
    while on <= LAST:
        if on.weekday() < 5:
            days.append(on)
        on += timedelta(days=1)
    return days


def _closes(days: list[date]) -> dict[str, list[Decimal]]:
    rng = random.Random(67)
    out: dict[str, list[Decimal]] = {}
    for symbol, (first, drift, spread) in STOCKS.items():
        level = float(first)
        series = []
        for _ in days:
            series.append(D(f"{level:.2f}"))
            level *= 1 + rng.gauss(drift, spread)
        out[symbol] = series
    return out


def _inputs(folder: Path) -> FileProvider:
    days = _sessions()
    closes = _closes(days)
    (folder / "calendar.csv").write_text(
        "exchange,date\n" + "".join(f"XNYS,{d.isoformat()}\n" for d in days), encoding="utf-8"
    )
    lines = ["symbol,date,price"]
    for symbol, series in closes.items():
        lines += [f"{symbol},{d.isoformat()},{p}" for d, p in zip(days, series, strict=True)]
    (folder / "prices.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    actions = ["symbol,action_type,ex_date,split_numerator,split_denominator,cash_amount"]
    for symbol, paid in DIVIDENDS.items():
        for year in (2023, 2024, 2025):
            for month in (3, 6, 9, 12):
                ex = date(year, month, 15)
                while ex.weekday() >= 5:
                    ex += timedelta(days=1)
                actions.append(f"{symbol},cash_dividend,{ex.isoformat()},,,{paid}")
    (folder / "actions.csv").write_text("\n".join(actions) + "\n", encoding="utf-8")
    return FileProvider(
        price_file=folder / "prices.csv",
        action_file=folder / "actions.csv",
        calendar_file=folder / "calendar.csv",
    )


def build(path: Path) -> Path:
    """Write the history to *path*, which must not exist, and return it."""
    clock = FixedClock(datetime(2026, 1, 2, tzinfo=UTC))
    con = open_index(path, must_exist=False)
    try:
        bmk_schema.initialise(con, clock=clock, applied_by="portable tests")
        repos = IndexRepositories(con, clock=clock)
        with tempfile.TemporaryDirectory() as scratch:
            provider = _inputs(Path(scratch))
            with transaction(con):
                index_definition.create(
                    repos,
                    IndexMeta(
                        index_name=NAME,
                        description="Generated for risky's tests: seeded random walks.",
                        base_date=BASE,
                        base_level=D(1000),
                        currency="USD",
                        calendar="XNYS",
                    ),
                    version="0.0.0+tests",
                    schema_version=bmk_schema.CURRENT_BMK_SCHEMA_VERSION,
                )
                ids = {}
                for symbol in STOCKS:
                    ids[symbol] = index_definition.add_security(
                        repos,
                        SyntheticSecurity(
                            security_id=0,
                            symbol=symbol,
                            security_type=SecurityType.EQUITY,
                            source="tests",
                            name=f"{symbol} (test)",
                            issuer_key=f"TEST-{symbol}",
                        ),
                    )
                    repos.add_symbol(ids[symbol], symbol, date.min, None, "tests")
                index_definition.set_methodology(
                    repos, BASE, Weighting.CUSTOM, RebalanceRule.QUARTERLY, note="Tests."
                )
                index_definition.reconstitute(
                    repos, BASE, [Member(ids[s], weight=w) for s, w in WEIGHTS.items()]
                )
                index_inputs.refresh(repos, provider, through=LAST)
                index_definition.accept_proposals(
                    repos, index_definition.propose_schedules(repos), source="file"
                )
    finally:
        con.close()
    return path


def price_portfolio(path: Path, start: date) -> None:
    """Price *path*'s holdings of these five symbols at every session from *start*.

    `risky backtest` values a `.port`'s book at the end of every session
    before one it tests, and the sample portfolio is priced about monthly.
    These are the history's own closes, from a source of their own, so each
    session's weights are valued at the prices its returns are read from.
    """
    days = [d for d in _sessions() if d >= start]
    closes = _closes(_sessions())
    first = len(_sessions()) - len(days)
    stamp = datetime(2026, 1, 2, tzinfo=UTC)
    con = open_portfolio(path)
    try:
        repos = Repositories(con, clock=FixedClock(stamp))
        by_symbol = {i.symbol: i for i in repos.instruments.all()}
        with transaction(con):
            for symbol, series in closes.items():
                instrument = by_symbol.get(symbol)
                if instrument is None or instrument.instrument_id is None:
                    continue
                for offset, day in enumerate(days):
                    repos.prices.add(
                        Price(
                            instrument_id=instrument.instrument_id,
                            price_date=day,
                            price=series[first + offset],
                            source="risky-tests",
                            as_of=stamp,
                        )
                    )
    finally:
        con.close()
