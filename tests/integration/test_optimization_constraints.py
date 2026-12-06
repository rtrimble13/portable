"""A constraints file, read and resolved against the sample books, then solved. Issue #17.

The model book is `examples/sample_model.bmk` on 2025-06-30, holding ALFA,
BRAV, CHAR and DELT. The tracking-error benchmark is `examples/sample.bmk`, the
cap-weighted index, which by then holds ECHO in DELT's place, so the book is
extended by ECHO before its history is read.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import numpy as np
import pytest

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INFEASIBLE, E_OPT_INPUT
from portable_core.optimize.constraints import Group, NoTradeBand, TrackingError, Turnover
from portable_core.optimize.estimate import CovarianceMethod, estimate_covariance
from portable_core.optimize.problem import Objective, optimize
from portable_core.persistence.connection import open_index, open_portfolio
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import optimization_constraints as oc
from portable_core.services import optimization_inputs as inputs
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

EXAMPLES = ROOT / "examples"
ON = date(2025, 6, 30)


@pytest.fixture
def files(tmp_path: Path) -> Path:
    for name in ("sample.bmk", "sample_model.bmk", "sample.port"):
        shutil.copyfile(EXAMPLES / name, tmp_path / name)
    return tmp_path


@pytest.fixture
def model(files: Path) -> Iterator[IndexRepositories]:
    con = open_index(files / "sample_model.bmk", read_only=True)
    try:
        yield IndexRepositories(con)
    finally:
        con.close()


@pytest.fixture
def port(files: Path) -> Iterator[Repositories]:
    con = open_portfolio(files / "sample.port", read_only=True)
    try:
        yield Repositories(con)
    finally:
        con.close()


def _write(folder: Path, text: str) -> Path:
    path = folder / "constraints.toml"
    path.write_text(text, encoding="utf-8")
    return path


FULL = """
[box]
max = 0.45

[[group]]
name = "alfa and brav"
members = ["ALFA", "BRAV"]
max = 0.55

[turnover]
max = 0.30

[tracking_error]
max = 0.03
benchmark = "sample.bmk"

[no_trade_band]
width = 0.10
targets = "sample_model.bmk"
"""


def test_a_constraints_file_reads_every_number_as_decimal(files: Path) -> None:
    read = oc.read_constraints(_write(files, FULL))
    assert read.box is not None and read.box.max == D("0.45")
    assert isinstance(read.box.max, D)
    assert read.groups[0].max == D("0.55")
    assert read.turnover == D("0.30")
    assert read.tracking_error is not None
    assert read.tracking_error.benchmark == files / "sample.bmk"
    assert read.band is not None and read.band.targets == files / "sample_model.bmk"


def test_an_unknown_key_is_refused_never_ignored(files: Path) -> None:
    with pytest.raises(ValidationError) as refused:
        oc.read_constraints(_write(files, "[turnover]\nmx = 0.1\n"))
    assert refused.value.code == E_OPT_INPUT
    assert "mx" in refused.value.message


def test_a_group_by_asset_class_on_a_bmk_is_refused(
    files: Path, model: IndexRepositories
) -> None:
    read = oc.read_constraints(
        _write(files, '[[group]]\nname = "equity"\nasset_class = "us_equity"\nmax = 0.5\n')
    )
    book = inputs.book_from_index(model, ON)
    with pytest.raises(ValidationError, match="holds no classification"):
        oc.resolve_constraints(read, book, on=ON)


def test_band_targets_are_the_model_weights(files: Path, model: IndexRepositories) -> None:
    read = oc.read_constraints(_write(files, FULL))
    book = oc.extend(inputs.book_from_index(model, ON), oc.assets_named(read, ON))
    band = next(
        s for s in oc.resolve_constraints(read, book, on=ON) if isinstance(s, NoTradeBand)
    )
    assert band.targets == {
        "ALFA": D("0.40"),
        "BRAV": D("0.25"),
        "CHAR": D("0.20"),
        "DELT": D("0.15"),
        "ECHO": D(0),
    }


def test_a_band_that_pins_past_a_group_cap_is_named_as_the_conflict(
    files: Path, model: IndexRepositories
) -> None:
    """On 2025-06-30 the book sits on its targets, so the band holds ALFA at 0.40
    and BRAV at 0.25: 0.65 together, against the group's 0.55."""
    read = oc.read_constraints(_write(files, FULL))
    book = oc.extend(inputs.book_from_index(model, ON), oc.assets_named(read, ON))
    specs = oc.resolve_constraints(read, book, on=ON)
    history = inputs.history_for(book, model, through=date(2025, 12, 31), months=11)
    covariance = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    with pytest.raises(ValidationError) as refused:
        optimize(
            book.labels,
            covariance.matrix,
            specs,
            objective=Objective.MINIMUM_VARIANCE,
            current=book.weights,
        )
    assert refused.value.code == E_OPT_INFEASIBLE
    assert refused.value.context["conflict"] == ["alfa and brav", "no_trade_band"]
    assert "no_trade_band: ALFA held at 0.40" in refused.value.context["rows"]


SOLVE = """
[box]
max = 0.45

[[group]]
name = "alfa and brav"
members = ["ALFA", "BRAV"]
max = 0.55

[turnover]
max = 0.30

[tracking_error]
max = 0.03
benchmark = "sample.bmk"
"""


def test_the_file_resolved_and_solved_on_the_model(
    files: Path, model: IndexRepositories
) -> None:
    read = oc.read_constraints(_write(files, SOLVE))
    book = inputs.book_from_index(model, ON)
    assert oc.assets_named(read, ON) == ("ALFA", "BRAV", "CHAR", "ECHO")
    book = oc.extend(book, oc.assets_named(read, ON))
    assert book.labels == ("ALFA", "BRAV", "CHAR", "DELT", "ECHO")
    assert book.weights["ECHO"] == 0

    specs = oc.resolve_constraints(read, book, on=ON)
    te = next(s for s in specs if isinstance(s, TrackingError))
    assert te.benchmark["DELT"] == 0  # the index's full membership leaves it out
    assert "built composition at the close of 2025-06-30" in te.source

    history = inputs.history_for(book, model, through=date(2025, 12, 31), months=11)
    covariance = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    result = optimize(
        book.labels,
        covariance.matrix,
        specs,
        objective=Objective.MINIMUM_VARIANCE,
        current=book.weights,
    )
    slack = D("1E-7")
    assert all(w <= D("0.45") + slack for w in result.weights)
    assert result.weight("ALFA") + result.weight("BRAV") <= D("0.55") + slack
    assert result.turnover is not None and result.turnover.one_way <= D("0.30") + slack
    active = np.array([float(result.weight(a) - te.benchmark[a]) for a in book.labels])
    sigma = np.array([[float(v) for v in row] for row in covariance.matrix])
    assert float(np.sqrt(active @ sigma @ active)) <= 0.03 + 1e-7
    assert [c.name for c in result.constraints] == [
        "budget",
        "box",
        "alfa and brav",
        "turnover",
        "tracking_error",
    ]
    assert "alfa and brav" in result.active


def test_a_port_group_by_asset_class_counts_every_holding(
    files: Path, port: Repositories
) -> None:
    read = oc.read_constraints(
        _write(files, '[[group]]\nname = "equity"\nasset_class = "us_equity"\nmax = 0.5\n')
    )
    book = inputs.book_from_portfolio(
        port, date(2025, 12, 31), name="s", staleness_tolerance_days=5
    )
    (group,) = oc.resolve_constraints(read, book, on=date(2025, 12, 31), repos=port)
    assert isinstance(group, Group)
    assert set(group.members) == {"AAPL", "ACME", "NEWCO", "VTI"}
    assert group.basis == "asset_class=us_equity"


def test_a_port_group_by_sector_refuses_a_holding_with_none(
    files: Path, port: Repositories
) -> None:
    read = oc.read_constraints(
        _write(files, '[[group]]\nname = "tech"\nsector = "Technology"\nmax = 0.2\n')
    )
    book = inputs.book_from_portfolio(
        port, date(2025, 12, 31), name="s", staleness_tolerance_days=5
    )
    with pytest.raises(ValidationError) as refused:
        oc.resolve_constraints(read, book, on=date(2025, 12, 31), repos=port)
    assert "never left out" in (refused.value.remedy or "")
    assert set(refused.value.context["assets"]) == {"T-4.25-2030", "VTI"}


def test_a_port_tracking_error_benchmark_is_the_assigned_one(
    files: Path, port: Repositories
) -> None:
    on = date(2025, 12, 31)
    book = inputs.book_from_portfolio(port, on, name="s", staleness_tolerance_days=5)

    assigned = oc.read_constraints(
        _write(files, '[tracking_error]\nmax = 0.05\nbenchmark = "sample.bmk"\n')
    )
    extended = oc.extend(book, oc.assets_named(assigned, on))
    (te,) = oc.resolve_constraints(assigned, extended, on=on, repos=port)
    assert isinstance(te, TrackingError)
    assert te.source.endswith("the portfolio's assigned benchmark")

    other = oc.read_constraints(
        _write(files, '[tracking_error]\nmax = 0.05\nbenchmark = "sample_model.bmk"\n')
    )
    extended = oc.extend(book, oc.assets_named(other, on))
    with pytest.raises(ValidationError, match="the portfolio's benchmark on 2025-12-31 is"):
        oc.resolve_constraints(other, extended, on=on, repos=port)

    stated = oc.read_constraints(
        _write(
            files,
            '[tracking_error]\nmax = 0.05\nbenchmark = "sample_model.bmk"\nassigned = false\n',
        )
    )
    (te,) = oc.resolve_constraints(stated, extended, on=on, repos=port)
    assert isinstance(te, TrackingError)
    assert "assigned" not in te.source


def test_a_turnover_cap_reads_into_its_spec(files: Path, model: IndexRepositories) -> None:
    read = oc.read_constraints(_write(files, "[turnover]\nmax = 0.1\n"))
    (spec,) = oc.resolve_constraints(read, inputs.book_from_index(model, ON), on=ON)
    assert isinstance(spec, Turnover) and spec.cap == D("0.1")
