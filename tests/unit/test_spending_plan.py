"""Reading a spending plan: every number a `Decimal`, every key known. ADR 0068 §3.

The refusals are the point: a plan that says nothing about d, or something
`spend` could only honour by guessing, stops here.
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from portable_core.domain.spending import RateBasis, RateForm, WeightShape
from portable_core.errors import PortfolioFileError, ValidationError
from portable_core.errors.kinds import E_SPEND_NO_RATE, E_SPEND_PLAN
from portable_core.services.spending_plan import read_plan

pytestmark = pytest.mark.unit

PLAN = """\
[plan]
start = 2026-01-01
years = 3
dollars_of = 2026-01-01

[rate]
value = 0.035
source = "a test"
basis = "real"
form = "geometric"

[weights]
shape = "constant"

[sleeve]
classes = ["us_equity", "cash"]
reserve = 1000.10

[ladder]
classes = ["tips"]
cash_flows = [100, 200.5, 0]
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plan.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _refused(tmp_path: Path, text: str, code: str = E_SPEND_PLAN) -> ValidationError:
    with pytest.raises(ValidationError) as refused:
        read_plan(_write(tmp_path, text))
    assert refused.value.code == code
    return refused.value


def test_a_plan_is_read_exactly_and_hashed(tmp_path: Path) -> None:
    path = _write(tmp_path, PLAN)
    plan = read_plan(path)
    assert plan.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (plan.start, plan.years, plan.dollars_of) == (date(2026, 1, 1), 3, date(2026, 1, 1))
    assert plan.rate.value == D("0.035")
    assert (plan.rate.basis, plan.rate.form) == (RateBasis.REAL, RateForm.GEOMETRIC)
    assert plan.shape is WeightShape.CONSTANT and plan.weights == (D(1),) * 3
    assert plan.reserve == D("1000.10")
    assert plan.ladder_cash_flows == (D(100), D("200.5"), D(0))
    assert all(isinstance(v, D) for v in plan.ladder_cash_flows)


def test_stated_weights_are_read_one_per_year(tmp_path: Path) -> None:
    text = PLAN.replace('shape = "constant"', 'shape = "stated"\nby_year = [1.1, 1, 0.9]')
    assert read_plan(_write(tmp_path, text)).weights == (D("1.1"), D(1), D("0.9"))


def test_a_plan_with_no_rate_is_refused(tmp_path: Path) -> None:
    """ADR 0068 §5: there is no default d."""
    text = PLAN.replace("value = 0.035\n", "")
    refused = _refused(tmp_path, text, E_SPEND_NO_RATE)
    assert "no default" in (refused.remedy or "")


def test_a_rate_with_no_source_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, PLAN.replace('source = "a test"\n', ""), E_SPEND_NO_RATE)


def test_an_unknown_key_is_refused_not_ignored(tmp_path: Path) -> None:
    refused = _refused(tmp_path, PLAN.replace("reserve = 1000.10", "reserv = 1000.10"))
    assert refused.context["unknown"] == ["reserv"]


def test_a_ladder_missing_a_year_is_refused(tmp_path: Path) -> None:
    refused = _refused(tmp_path, PLAN.replace("[100, 200.5, 0]", "[100, 200.5]"))
    assert "never read as zero" in (refused.remedy or "")


def test_a_weight_of_zero_is_refused(tmp_path: Path) -> None:
    text = PLAN.replace('shape = "constant"', 'shape = "stated"\nby_year = [1, 0, 1]')
    _refused(tmp_path, text)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('basis = "real"', 'basis = "nominal"'),  # nominal with no inflation
        ('form = "geometric"', 'form = "arithmetic"'),  # arithmetic with no volatility
        ('basis = "real"', 'basis = "real"\ninflation = 0.02'),  # real with an inflation
        ('basis = "real"', 'basis = "Real"'),
    ],
)
def test_the_rate_must_say_what_it_is(tmp_path: Path, old: str, new: str) -> None:
    _refused(tmp_path, PLAN.replace(old, new))


def test_amounts_need_the_date_of_their_dollars(tmp_path: Path) -> None:
    _refused(tmp_path, PLAN.replace("dollars_of = 2026-01-01\n", ""))


def test_a_class_in_both_parts_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, PLAN.replace('classes = ["tips"]', 'classes = ["cash"]'))


def test_a_text_number_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, PLAN.replace("value = 0.035", 'value = "0.035"'))


def test_a_plan_with_no_ladder_holds_none(tmp_path: Path) -> None:
    text = PLAN.split("[ladder]")[0].replace("reserve = 1000.10", "reserve = 0")
    text = text.replace("dollars_of = 2026-01-01\n", "")
    plan = read_plan(_write(tmp_path, text))
    assert (plan.ladder_classes, plan.ladder_cash_flows, plan.dollars_of) == ((), None, None)


def test_a_missing_plan_file_is_a_file_error(tmp_path: Path) -> None:
    with pytest.raises(PortfolioFileError):
        read_plan(tmp_path / "absent.toml")


def test_a_target_is_read_relative_to_the_plan(tmp_path: Path) -> None:
    text = PLAN.replace(
        "reserve = 1000.10", 'reserve = 1000.10\ntarget = "model.bmk"\ntarget_sha256 = "ABC"'
    )
    plan = read_plan(_write(tmp_path, text))
    assert plan.target == tmp_path / "model.bmk"
    assert plan.target_sha256 == "abc"
