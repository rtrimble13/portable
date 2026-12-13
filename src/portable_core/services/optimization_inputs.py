"""What `po` reads from a file: a book, and its assets' monthly total returns. ADR 0061 §2-§3.

`Decimal` only: :mod:`portable_core.optimize.estimate` turns the
:class:`~portable_core.optimize.estimate.History` built here into estimates.

* **A book from a `.bmk`** is the weights a custom-weighted index declares on
  a date: its membership, read with no build. An index weighted any other way
  has weights that follow from prices, and is refused as a book.
* **A book from a `.port`** is every account's holdings at ``--as-of``,
  valued as a snapshot values them, by instrument, with cash as one line.
  Cash is never dropped. A holding that cannot be valued refuses the book.
* **The history** is each asset's monthly total return, computed from a
  `.bmk`'s stored unadjusted closes, splits and dividends exactly as the
  index engine computes a total-return level: shares split at the open, and a
  dividend reinvested at its ex-date close. Nothing is read from an adjusted
  price series (ADR 0061's as-built section for #14). A `.port`'s assets are
  read from a `.bmk` that holds them, matched by fafnir id or by symbol.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.decimals import money_context
from portable_core.domain.book import CASH, Book, BookLine, BookSource
from portable_core.domain.dates import month_end
from portable_core.domain.index import EventType, Weighting
from portable_core.errors import DataUnavailableError, ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.estimate import Frequency, History
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import holdings as holdings_service
from portable_core.services.holdings import LineKind
from portable_core.services.index_construction import IndexInputs, inputs_of

__all__ = [
    "DEFAULT_MONTHS",
    "book_from_index",
    "book_from_portfolio",
    "daily_history_for",
    "daily_total_returns",
    "history_for",
    "monthly_total_returns",
    "session_window",
    "window_months",
]

#: Five years of monthly returns: the default window, stated on every estimate.
DEFAULT_MONTHS: Final = 60

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TERMINAL = frozenset({EventType.DELISTING, EventType.CASH_MERGER, EventType.STOCK_MERGER})


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── a book from a .bmk ───────────────────────────────────────────────────────


def book_from_index(repos: IndexRepositories, on: date) -> Book:
    """The weights a custom-weighted index declares on *on*. ADR 0061 §2.

    Its membership in force that day, read with no build: the targets as
    declared, not the weights prices have drifted them to.
    """
    meta = repos.index_meta()
    if on < meta.base_date:
        raise _refuse(
            f"{on.isoformat()} precedes {meta.index_name}'s base date "
            f"{meta.base_date.isoformat()}",
            remedy="Ask for a date on or after the base date.",
        )
    methods = [m for m in repos.methodologies() if m.effective_from <= on]
    recons = [r for r in repos.reconstitutions() if r.effective_date <= on]
    if not methods or not recons:
        raise _refuse(
            f"{meta.index_name} declares no membership on {on.isoformat()}",
            remedy="`bmk methodology set` and `bmk reconstitute` from the base date.",
        )
    method = max(methods, key=lambda m: m.effective_from)
    if method.weighting is not Weighting.CUSTOM:
        raise _refuse(
            f"{meta.index_name} is {method.weighting}-weighted on {on.isoformat()}: its "
            "weights follow from prices, and only a custom index declares them",
            remedy=(
                "Write the allocation as a custom index: `bmk methodology set --weighting "
                "custom`, then `bmk reconstitute SYMBOL=WEIGHT ...` or `--from weights.csv`."
            ),
            weighting=str(method.weighting),
        )
    recon = max(recons, key=lambda r: r.effective_date)
    lines = []
    for member in recon.members:
        if member.weight is None:
            raise _refuse(
                f"a member of the reconstitution of {recon.effective_date.isoformat()} "
                "states no weight",
                remedy="Under `custom` every member states its weight.",
            )
        security = repos.security(member.security_id)
        lines.append(
            BookLine(
                label=security.symbol,
                weight=member.weight,
                security_id=security.security_id,
                fafnir_sid=security.fafnir_sid,
            )
        )
    return Book(source=BookSource.INDEX, name=meta.index_name, as_of=on, lines=tuple(lines))


# ── a book from a .port ──────────────────────────────────────────────────────


def _fafnir_sid(provider_ref: str | None) -> int | None:
    ref = provider_ref or ""
    if not ref.startswith("security_id="):
        return None
    return int(ref.removeprefix("security_id=").split(";")[0])


def book_from_portfolio(
    repos: Repositories, as_of: date, *, name: str, staleness_tolerance_days: int
) -> Book:
    """Every account's holdings at the end of *as_of*, as weights by instrument.

    Valued as `pt holdings` and a snapshot value them. A bond's accrued
    interest is part of its value; an accrued dividend is cash receivable and
    joins cash; operating cash outside the total stays outside it. Each
    account's cash, a margin loan included, is one ``cash`` line, never
    dropped. A line that cannot be valued refuses the book: a weight computed
    without it would be wrong for every other line.
    """
    view, _ = holdings_service.holdings_on(
        repos, repos.accounts.all(), as_of, staleness_tolerance_days=staleness_tolerance_days
    )
    if view.unvalued:
        raise DataUnavailableError(
            f"{len(view.unvalued)} holding(s) of {name} cannot be valued on "
            f"{as_of.isoformat()}, so no weight can be",
            code=E_OPT_INPUT,
            remedy="Price them (`pt price`), or ask for a date they are priced on.",
            unvalued=[f"{u.account}:{u.symbol} ({u.code})" for u in view.unvalued],
        )
    total = view.total_market_value
    if total is None or total <= 0:
        raise _refuse(
            f"{name} is worth {total} on {as_of.isoformat()}: there is nothing to weigh",
            remedy="A book is a share of a positive total.",
        )
    values: dict[int, Decimal] = {}
    instruments = {}
    cash = _ZERO
    with money_context():
        for line in view.lines:
            if not line.in_total:
                continue
            assert line.market_value is not None
            if line.kind in (LineKind.LEG, LineKind.ACCRUED_INTEREST):
                assert line.instrument is not None
                key = line.instrument.instrument_id
                instruments[key] = line.instrument
                values[key] = values.get(key, _ZERO) + line.market_value
            else:
                cash += line.market_value
        lines = [
            BookLine(
                label=instruments[key].symbol,
                weight=values[key] / total,
                instrument_id=key,
                fafnir_sid=_fafnir_sid(instruments[key].provider_ref),
                market_value=values[key],
            )
            for key in sorted(values, key=lambda k: (instruments[k].symbol, k))
        ]
        lines.append(BookLine(label=CASH, weight=cash / total, market_value=cash))
    labels = [line.label for line in lines]
    twice = sorted({label for label in labels if labels.count(label) > 1})
    if twice:
        raise _refuse(
            f"{', '.join(twice)} names more than one holding of {name}",
            remedy="Each asset of a book is named once. Correct the symbol (ADR 0034).",
        )
    return Book(
        source=BookSource.PORTFOLIO,
        name=name,
        as_of=as_of,
        lines=tuple(lines),
        total_market_value=total,
    )


# ── the months ───────────────────────────────────────────────────────────────


def window_months(through: date, months: int) -> tuple[date, ...]:
    """The *months* calendar month ends up to the last one on or before *through*."""
    if months < 1:
        raise _refuse(f"a window of {months} months", remedy="A window of one month or more.")
    last = month_end(through)
    if last != through:
        last = month_end(date(through.year, through.month, 1) - timedelta(days=1))
    ends = [last]
    while len(ends) < months:
        first = date(ends[-1].year, ends[-1].month, 1)
        ends.append(month_end(first - timedelta(days=1)))
    return tuple(reversed(ends))


def session_window(
    sessions: Sequence[date], through: date, count: int
) -> tuple[date, tuple[date, ...]]:
    """The last *count* of *sessions* on or before *through*, and the session before them.

    Each daily return is measured from the session before it, so a window of
    *count* returns reads *count* + 1 sessions.
    """
    if count < 1:
        raise _refuse(
            f"a window of {count} sessions", remedy="A window of one session or more."
        )
    held = sorted(day for day in sessions if day <= through)
    if len(held) < count + 1:
        first = held[0].isoformat() if held else "none"
        raise DataUnavailableError(
            f"the history's calendar holds {len(held)} session(s) on or before "
            f"{through.isoformat()}, from {first}: {count} daily returns read {count + 1}, "
            "the first measured from the session before it",
            code=E_OPT_INPUT,
            remedy="A shorter window, or a .bmk refreshed further back (`bmk refresh`).",
            sessions=len(held),
            window=count,
        )
    return held[-count - 1], tuple(held[-count:])


def _last_session(sessions: Sequence[date], on: date) -> date | None:
    found = None
    for day in sessions:
        if day > on:
            break
        found = day
    return found


# ── one security's total returns ─────────────────────────────────────────────


class _Walk:
    """One share of a security, held as the index engine holds it, session by session.

    A split multiplies the shares at the open of its ex-date; a spinoff adds
    the received shares, valued at their close; a dividend is reinvested at
    its ex-date close. A missing close inside the security's history, or a
    delisting or merger before *last*, is refused: a price is never carried
    forward.
    """

    def __init__(self, inputs: IndexInputs, security_id: int, last: date) -> None:
        self.inputs = inputs
        self.security_id = security_id
        self.symbol = inputs.securities[security_id].symbol
        closes = [day for (sid, day) in inputs.closes if sid == security_id]
        self.first = min(closes) if closes else None
        self.splits = {
            s.ex_date: s.ratio for s in inputs.splits if s.security_id == security_id
        }
        dividends: dict[date, Decimal] = defaultdict(lambda: _ZERO)
        for d in inputs.dividends:
            if d.security_id == security_id:
                dividends[d.ex_date] += d.amount
        self.dividends = dividends
        self.spinoffs = [
            e
            for e in inputs.events
            if e.security_id == security_id and e.event_type is EventType.SPINOFF
        ]
        for event in inputs.events if self.first is not None else ():
            if (
                event.security_id == security_id
                and event.event_type in _TERMINAL
                and event.event_date <= last
            ):
                raise _refuse(
                    f"{self.symbol} left on {event.event_date.isoformat()} "
                    f"({event.event_type}): it has no history to {last.isoformat()}",
                    remedy="A security that no longer trades is not an asset to estimate.",
                    security=self.symbol,
                )

    def close(self, day: date, sid: int | None = None) -> Decimal:
        sid = self.security_id if sid is None else sid
        found = self.inputs.closes.get((sid, day))
        if found is None:
            raise _refuse(
                f"{self.inputs.securities[sid].symbol} has no close on {day.isoformat()}, a "
                "session inside its history",
                remedy=(
                    "Refresh the .bmk, or supply the close from a file. A price is never "
                    "carried forward into a return."
                ),
                security=self.inputs.securities[sid].symbol,
                date=day.isoformat(),
            )
        return found

    def session(self, day: date) -> tuple[Decimal, Decimal, Decimal]:
        """*day*'s split ratio, the value one share became, and its close."""
        today = self.close(day)
        value = today + self.dividends.get(day, _ZERO)
        for event in self.spinoffs:
            if event.event_date == day:
                assert event.received_ratio is not None
                assert event.received_security_id is not None
                value += event.received_ratio * self.close(day, event.received_security_id)
        return self.splits.get(day, _ONE), value, today


def monthly_total_returns(
    inputs: IndexInputs, security_id: int, months: Sequence[date]
) -> dict[date, Decimal]:
    """*security_id*'s total return over each month ending in *months*.

    One share held from the previous month's last session to this month's,
    as :class:`_Walk` holds it. A month before the security's first close has
    no return.
    """
    sessions = sorted(inputs.trading_days)
    walk = _Walk(inputs, security_id, months[-1])
    if walk.first is None:
        return {}
    out: dict[date, Decimal] = {}
    with money_context():
        for end_of_month in months:
            start_of_month = date(end_of_month.year, end_of_month.month, 1)
            start = _last_session(sessions, start_of_month - timedelta(days=1))
            end = _last_session(sessions, end_of_month)
            if start is None or end is None or start < walk.first or end <= start:
                continue
            growth = _ONE
            prior = walk.close(start)
            for day in (s for s in sessions if start < s <= end):
                ratio, value, today = walk.session(day)
                growth = growth * ratio * value / prior
                prior = today
            out[end_of_month] = growth - _ONE
    return out


def daily_total_returns(
    inputs: IndexInputs, security_id: int, previous: date, sessions: Sequence[date]
) -> dict[date, Decimal]:
    """*security_id*'s total return over each of *sessions*, from the session before.

    The same walk as :func:`monthly_total_returns`, one session at a time,
    so a month's daily returns compound to its monthly return. A session on
    or before the security's first close has no return.
    """
    walk = _Walk(inputs, security_id, sessions[-1])
    if walk.first is None:
        return {}
    out: dict[date, Decimal] = {}
    prior_day = previous
    with money_context():
        for day in sessions:
            if prior_day >= walk.first:
                ratio, value, _ = walk.session(day)
                out[day] = ratio * value / walk.close(prior_day) - _ONE
            prior_day = day
    return out


# ── a book's history ─────────────────────────────────────────────────────────


def _match(
    book: Book, inputs: IndexInputs, index: IndexRepositories, on: date
) -> dict[str, int]:
    """Each risky line of *book* to the `.bmk` security its returns are read from."""
    by_fafnir = {
        s.fafnir_sid: s for s in inputs.securities.values() if s.fafnir_sid is not None
    }
    matched: dict[str, int] = {}
    unmatched: list[str] = []
    for line in book.lines:
        if line.is_cash:
            continue
        # A `.bmk` book's own id, only while it names the same security here:
        # the history may be read from another `.bmk`, whose ids are its own.
        same = inputs.securities.get(line.security_id) if line.security_id else None
        if book.source is BookSource.INDEX and same is not None and same.symbol == line.label:
            matched[line.label] = same.security_id
            continue
        if line.fafnir_sid is not None and line.fafnir_sid in by_fafnir:
            matched[line.label] = by_fafnir[line.fafnir_sid].security_id
            continue
        found = index.resolve(line.label.strip().upper(), on)
        if len(found) == 1 and (
            line.fafnir_sid is None
            or found[0].fafnir_sid is None
            or found[0].fafnir_sid == line.fafnir_sid
        ):
            matched[line.label] = found[0].security_id
        else:
            unmatched.append(line.label)
    if unmatched:
        raise _refuse(
            f"the .bmk holds no single security for {', '.join(unmatched)}",
            remedy=(
                "`bmk security add` each to the .bmk the history is read from, and "
                "`bmk refresh` it over the window."
            ),
            unmatched=unmatched,
        )
    return matched


def history_for(
    book: Book,
    index: IndexRepositories,
    *,
    through: date,
    months: int = DEFAULT_MONTHS,
) -> History:
    """*book*'s assets' monthly total returns, read from *index*, over *months* months.

    The window ends at the last calendar month end on or before *through*.
    The `.bmk` must reach it: its calendar holds a session after that month
    end, or the month end itself. Cash is riskless: it has no returns.
    """
    inputs = inputs_of(index)
    window = window_months(through, months)
    sessions = sorted(inputs.trading_days)
    last_month = window[-1]
    if not sessions or not (sessions[-1] > last_month or sessions[-1] == last_month):
        reached = sessions[-1].isoformat() if sessions else "nowhere"
        raise DataUnavailableError(
            f"{inputs.meta.index_name}'s calendar reaches {reached}, so the month to "
            f"{last_month.isoformat()} is not known to be whole",
            code=E_OPT_INPUT,
            remedy=f"`bmk refresh` it through a session after {last_month.isoformat()}.",
        )
    matched = _match(book, inputs, index, through)
    returns: dict[str, Mapping[date, Decimal]] = {
        label: monthly_total_returns(inputs, sid, window) for label, sid in matched.items()
    }
    return History(
        source=(
            f"{inputs.meta.index_name}: monthly total returns from its stored unadjusted "
            "closes, splits and dividends, each dividend reinvested at its ex-date close"
        ),
        assets=book.labels,
        months=window,
        returns=returns,
        riskless=frozenset(line.label for line in book.lines if line.is_cash),
    )


def daily_history_for(
    book: Book,
    index: IndexRepositories,
    *,
    through: date,
    sessions: int,
) -> History:
    """*book*'s assets' daily total returns, read from *index*, over *sessions* sessions.

    The window is the last *sessions* sessions of the `.bmk`'s calendar on or
    before *through* (ADR 0067 §4); the result names its last session, which
    a caller states beside every figure. Cash is riskless: it has no returns.
    """
    inputs = inputs_of(index)
    previous, window = session_window(sorted(inputs.trading_days), through, sessions)
    matched = _match(book, inputs, index, through)
    returns: dict[str, Mapping[date, Decimal]] = {
        label: daily_total_returns(inputs, sid, previous, window)
        for label, sid in matched.items()
    }
    return History(
        source=(
            f"{inputs.meta.index_name}: daily total returns from its stored unadjusted "
            "closes, splits and dividends, each dividend reinvested at its ex-date close"
        ),
        assets=book.labels,
        months=window,
        returns=returns,
        riskless=frozenset(line.label for line in book.lines if line.is_cash),
        frequency=Frequency.DAILY,
        previous=previous,
    )
