"""`po optimize`'s target written back to a custom `.bmk`. Issue #18, ADR 0061 §7.

The book is `examples/sample_model.bmk` on 2025-12-31: ALFA .35, BRAV .25,
CHAR .20, ECHO .20, its membership from 2025-07-01, with eleven months of
history behind it. Capped at 0.30 an asset, its minimum-variance target
holds all four.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from portable_core.domain.book import CASH, BookLine
from portable_core.domain.index import RebalanceRule, Weighting
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_INDEX_DEFINITION, E_OPT_INPUT
from portable_core.optimize.estimate import CovarianceMethod
from portable_core.optimize.problem import Objective
from portable_core.persistence.connection import open_index, transaction
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services import index_definition
from portable_core.services import optimization as o
from portable_core.services import optimization_inputs as inputs
from portable_core.services import optimization_writeback as wb
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

ON = date(2025, 12, 31)
NEXT = date(2026, 1, 2)
LATEST = date(2025, 7, 1)


@pytest.fixture
def con(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", copy)
    connection = open_index(copy)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def model(con: sqlite3.Connection) -> IndexRepositories:
    return IndexRepositories(con)


@pytest.fixture
def target(model: IndexRepositories, tmp_path: Path) -> o.Optimization:
    capped = tmp_path / "capped.toml"
    capped.write_text("[box]\nmax = 0.30\n", encoding="utf-8")
    request = o.Request(
        objective=Objective.MINIMUM_VARIANCE,
        covariance=CovarianceMethod.LEDOIT_WOLF,
        months=11,
        constraints=capped,
    )
    return o.run(inputs.book_from_index(model, ON), model, request)


def _write(
    model: IndexRepositories, found: o.Optimization, on: date = NEXT, **kw: object
) -> wb.WriteBack:
    with transaction(model.con):
        return wb.write_back(model, found, on=on, reason="Quarterly review.", **kw)  # type: ignore[arg-type]


def test_a_target_written_back_is_a_dated_reconstitution(
    model: IndexRepositories, target: o.Optimization
) -> None:
    before = model.reconstitutions()
    written = _write(model, target)
    after = model.reconstitutions()
    # History is kept: every earlier membership is there, unchanged, and the
    # target is one more, from the date asked for.
    assert after[:-1] == before
    added = after[-1]
    assert added.effective_date == NEXT
    assert added.reconstitution_id == written.reconstitution_id
    assert added.corrects_reconstitution_id is None
    assert written.previous == LATEST
    # Weights stated to a basis point, summing to exactly 1, each within a
    # step of the solver's.
    weights = {
        model.security(m.security_id).symbol: m.weight
        for m in added.members
        if m.weight is not None
    }
    assert len(weights) == len(added.members)
    assert sum(weights.values(), D(0)) == 1
    assert all(w == w.quantize(D("0.0001")) for w in weights.values())
    for line in target.lines:
        assert abs(weights[line.asset] - line.target) < D("0.0001")
    # Read back as a book from that date, it is the target written.
    assert inputs.book_from_index(model, NEXT).weights == weights
    assert inputs.book_from_index(model, ON).weights == target.book.weights


def test_the_row_records_why_and_what_produced_it(
    model: IndexRepositories, target: o.Optimization
) -> None:
    _write(model, target)
    note = model.reconstitutions()[-1].note
    assert note is not None
    assert note.startswith("po optimize, written back: Quarterly review.")
    assert "theoretical, ex ante (PORT-GIPS-J04)" in note
    for digest in (target.hashes.parameters, target.hashes.book, target.hashes.history):
        assert digest in note
    assert "largest remainder to 0.0001" in note


def test_a_precision_states_the_weights_to_it(
    model: IndexRepositories, target: o.Optimization
) -> None:
    written = _write(model, target, precision=D("0.01"))
    assert all(m.weight == m.weight.quantize(D("0.01")) for m in written.members)
    assert sum(m.weight for m in written.members) == 1


def test_a_date_not_after_the_latest_membership_is_refused(
    model: IndexRepositories, target: o.Optimization
) -> None:
    _write(model, target)
    count = len(model.reconstitutions(include_corrected=True))
    for on in (NEXT, date(2026, 1, 1)):
        with pytest.raises(ValidationError, match="not after") as refused:
            _write(model, target, on)
        assert refused.value.code == E_OPT_INPUT
    assert len(model.reconstitutions(include_corrected=True)) == count


def test_a_date_before_the_estimate_is_refused(
    model: IndexRepositories, target: o.Optimization
) -> None:
    """A target estimated through 2025-12-31 is not a membership from any earlier close."""
    with pytest.raises(ValidationError, match="cannot be dated") as refused:
        _write(model, target, date(2025, 12, 30))
    assert refused.value.code == E_OPT_INPUT


def test_an_index_whose_method_sets_its_weights_is_refused(
    model: IndexRepositories, target: o.Optimization
) -> None:
    with transaction(model.con):
        index_definition.set_methodology(model, NEXT, Weighting.EQUAL, RebalanceRule.QUARTERLY)
    with pytest.raises(ValidationError, match="equal-weighted") as refused:
        _write(model, target, date(2026, 1, 5))
    assert refused.value.code == E_OPT_INPUT


def test_cash_in_the_target_is_refused(
    model: IndexRepositories, target: o.Optimization
) -> None:
    """A .bmk declares securities: a target holding cash cannot be written as one."""
    book = replace(target.book, lines=(*target.book.lines, BookLine(label=CASH, weight=D(0))))
    lines = (
        *(replace(line, target=line.target * D("0.9")) for line in target.lines),
        o.Line(CASH, D(0), D("0.1")),
    )
    with pytest.raises(ValidationError, match="in cash") as refused:
        _write(model, replace(target, book=book, lines=lines))
    assert refused.value.code == E_OPT_INPUT


def test_an_asset_the_index_does_not_hold_is_refused(
    model: IndexRepositories, target: o.Optimization
) -> None:
    lines = tuple(
        replace(line, asset="ZULU") if line.asset == "ECHO" else line for line in target.lines
    )
    with pytest.raises(ValidationError, match="holds no security ZULU") as refused:
        _write(model, replace(target, lines=lines))
    assert refused.value.code == E_INDEX_DEFINITION
    assert model.reconstitutions()[-1].effective_date == LATEST


def test_a_blank_reason_is_refused(model: IndexRepositories, target: o.Optimization) -> None:
    with pytest.raises(ValidationError, match="with its reason") as refused:
        wb.write_back(model, target, on=NEXT, reason="  ")
    assert refused.value.code == E_OPT_INPUT
