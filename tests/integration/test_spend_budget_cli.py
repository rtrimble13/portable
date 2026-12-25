"""`spend budget` through the CLI, on `examples/sample.port`. ADR 0068, issue #124.

The sample holds three classes on 2025-12-31: ``us_equity``, ``us_treasury``
and ``cash``. The plan here spends ``us_equity`` and ``cash`` as the sleeve
and holds ``us_treasury`` as the ladder. That is an example of the
arithmetic, not a TIPS ladder: TIPS are not held in a `.port` until LP-7.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

import portable_spend.app
import portable_spend.argv
from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.services.decumulation import annuity_due_rate
from tests.integration.conftest import ROOT, CliRunner, _module_runner
from tests.integration.test_global_flags_cli import _declared
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SCHEMA = "spend-budget-1.0.json"
AS_OF = "2025-12-31"

PLAN = """\
[plan]
name = "Example"
start = 2025-01-01
years = 30
dollars_of = 2025-12-01

[rate]
value = 0.035
source = "an example, not a forecast"
basis = "real"
form = "geometric"

[weights]
shape = "constant"

[sleeve]
classes = ["us_equity", "cash"]
reserve = 10000

[ladder]
classes = ["us_treasury"]
cash_flows = [{flows}]
""".replace("{flows}", ", ".join(["5000"] * 30))


@pytest.fixture
def port(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", copy)
    return str(copy)


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    path = tmp_path / "plan.toml"
    path.write_text(PLAN, encoding="utf-8")
    return path


@pytest.fixture
def run_spend(tmp_path: Path) -> CliRunner:
    return _module_runner("portable_spend", tmp_path)


def _budget(run_spend: CliRunner, port: str, plan: Path, *args: str) -> dict[str, Any]:
    payload = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), *args
    ).json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_the_budget_validates_and_is_labelled_theoretical(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    """PORT-GIPS-J04: a plan, not a return, and no GIPS disclaimer."""
    payload = _budget(run_spend, port, plan)
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert (
        data["footnotes"][: len(data["theoretical"]["statements"])]
        == (data["theoretical"]["statements"])
    )
    assert any("#33" in s for s in data["theoretical"]["statements"])
    assert "pre-tax" in data["title"]
    assert data["plan"]["sha256"] == hashlib.sha256(plan.read_bytes()).hexdigest()
    assert (data["year"]["year"], data["year"]["years_left"]) == (1, 30)


def test_the_budget_is_f_t_of_the_sleeve_less_the_reserve_plus_the_ladder(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    data = _budget(run_spend, port, plan)["data"]
    classes = {c["asset_class"]: c for c in data["classes"]}
    assert {c: classes[c]["part"] for c in classes} == {
        "us_equity": "sleeve",
        "cash": "sleeve",
        "us_treasury": "ladder",
    }
    with localcontext(PORTABLE_CONTEXT):
        sleeve = Decimal(classes["us_equity"]["value"]) + Decimal(classes["cash"]["value"])
        assert Decimal(data["sleeve"]["value"]) == sleeve
        # dollars_of is in the as-of month: the price level is 1, not assumed.
        assert data["price_level"] == {"value": "1", "stated": False}
        spendable = sleeve - Decimal(10000)
        assert Decimal(data["sleeve"]["spendable"]) == spendable
        f_t = Decimal(data["withdrawal_rate"])
        assert abs(f_t - annuity_due_rate(Decimal("0.035"), 30)) < Decimal("1E-30")
        assert Decimal(data["sleeve"]["withdrawal"]) == f_t * spendable
        assert Decimal(data["ladder"]["cash_flow"]) == Decimal(5000)
        assert Decimal(data["budget"]) == f_t * spendable + Decimal(5000)
    # The sample's sleeve and treasury, valued as `pt mark` values them.
    total = Decimal(classes["us_equity"]["value"]) + Decimal(classes["cash"]["value"])
    total += Decimal(classes["us_treasury"]["value"])
    assert total == Decimal("819681.51")


def test_a_price_level_brings_the_ladder_and_reserve_to_today(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    plan.write_text(PLAN.replace("dollars_of = 2025-12-01", "dollars_of = 2025-01-01"))
    refused = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-SPEND-PRICE-LEVEL"
    data = _budget(run_spend, port, plan, "--price-level", "1.027")["data"]
    assert data["price_level"] == {"value": "1.027", "stated": True}
    assert Decimal(data["sleeve"]["reserve"]) == Decimal("10270.000")
    assert Decimal(data["ladder"]["cash_flow"]) == Decimal("5135.000")


def test_a_class_the_plan_names_for_neither_part_is_refused(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    plan.write_text(PLAN.replace('classes = ["us_equity", "cash"]', 'classes = ["us_equity"]'))
    refused = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-SPEND-UNASSIGNED"
    assert refused["error"]["context"]["classes"] == ["cash"]


def test_a_holding_with_no_current_price_is_refused(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    """The sample is priced to 2025-12-31: three months on, every price is stale."""
    refused = run_spend(
        "--port", port, "--as-of", "2026-03-31", "budget", "--plan", str(plan),
        "--price-level", "1.01", expect=5,
    ).json()  # fmt: skip
    assert refused["error"]["code"] == "PT-E-SPEND-UNPRICED"


@pytest.mark.parametrize("as_of", ["2024-12-31", "2055-01-01"])
def test_a_date_outside_the_plan_is_refused(
    run_spend: CliRunner, port: str, plan: Path, as_of: str
) -> None:
    refused = run_spend(
        "--port", port, "--as-of", as_of, "budget", "--plan", str(plan), expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-SPEND-OUTSIDE-PLAN"


def test_a_plan_with_no_rate_is_refused(run_spend: CliRunner, port: str, plan: Path) -> None:
    plan.write_text(PLAN.replace("value = 0.035\n", ""))
    refused = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-SPEND-NO-RATE"


def test_the_target_is_recorded_by_its_hash_and_a_change_refused(
    run_spend: CliRunner, port: str, plan: Path, tmp_path: Path
) -> None:
    model = tmp_path / "model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", model)
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    with_target = PLAN.replace("reserve = 10000", 'reserve = 10000\ntarget = "model.bmk"')
    plan.write_text(with_target)
    target = _budget(run_spend, port, plan)["data"]["sleeve"]["target"]
    assert target["sha256"] == digest and target["name"]
    plan.write_text(
        with_target.replace('"model.bmk"', f'"model.bmk"\ntarget_sha256 = "{"0" * 64}"')
    )
    refused = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-SPEND-INPUT-CHANGED"
    assert refused["error"]["context"]["sha256"] == digest


def test_a_plan_with_no_ladder_spends_the_sleeve_alone(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    text = PLAN.split("[ladder]")[0].replace(
        '["us_equity", "cash"]', '["us_equity", "cash", "us_treasury"]'
    )
    plan.write_text(text)
    data = _budget(run_spend, port, plan)["data"]
    assert data["ladder"] is None
    assert data["budget"] == data["sleeve"]["withdrawal"]


def test_the_same_inputs_give_the_same_bytes(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    """Invariant 6: rebuilt, the budget is the same bytes, in every format."""
    for fmt in ("table", "csv", "markdown", "json"):
        runs = [
            run_spend(
                "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), fmt=fmt
            ).stdout
            for _ in range(2)
        ]
        if fmt == "json":
            runs = [_without_stamp(r) for r in runs]
        assert runs[0] == runs[1], fmt


def _without_stamp(out: str) -> str:
    payload = json.loads(out)
    payload.pop("generated_at")
    return json.dumps(payload, sort_keys=True)


def test_global_flags_mean_the_same_in_either_position(
    run_spend: CliRunner, port: str, plan: Path
) -> None:
    before = run_spend("--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan)).json()
    after = run_spend("budget", "--plan", str(plan), "--port", port, "--as-of", AS_OF).json()
    for payload in (before, after):
        payload.pop("generated_at")
    assert before == after


def test_spend_moves_exactly_the_flags_its_root_declares() -> None:
    flags, value_flags = _declared(portable_spend.app.app)
    assert set(portable_spend.argv.GLOBAL_FLAGS) == flags
    assert set(portable_spend.argv.GLOBAL_VALUE_FLAGS) == value_flags


def test_csv_is_the_budget_table(run_spend: CliRunner, port: str, plan: Path) -> None:
    out = run_spend(
        "--port", port, "--as-of", AS_OF, "budget", "--plan", str(plan), fmt="csv"
    ).stdout
    lines = out.splitlines()
    assert lines[0] == "Item,Amount,Rate"
    assert lines[-1].startswith("Budget,")
