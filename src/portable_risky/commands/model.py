"""The VaR method `risky var` and `risky backtest` share: its flags, notes and fields.

Both commands take the same flags and hand the same
:class:`~portable_core.services.var_models.VarModel` to their service, so the
VaR backtested is the VaR reported. What a method needs is checked there; what
is filled in here is only what has a default, and the result says it was one
(ADR 0067 §9).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

from portable_core.formatters import rate
from portable_risky.commands.common import choice, number

if TYPE_CHECKING:
    from portable_core.services.var_models import VarModel

__all__ = [
    "BlockLengthOption",
    "CovarianceOption",
    "DegreesOption",
    "DistributionOption",
    "EwmaOption",
    "MeanOption",
    "MethodOption",
    "ScenarioCountOption",
    "SeedOption",
    "fit_notes",
    "method_name",
    "model_data",
    "model_notes",
    "simulation_data",
    "var_model",
]

#: `risky vol`'s default covariance, and `po`'s.
DEFAULT_COVARIANCE: Final = "ledoit_wolf"
DEFAULT_MEAN: Final = "historical"

MethodOption = Annotated[
    str,
    typer.Option(
        "--method",
        help=(
            "historical (the default), parametric or monte_carlo (each with a "
            "--distribution), or block_bootstrap."
        ),
    ),
]
DistributionOption = Annotated[
    str | None,
    typer.Option(
        "--distribution",
        help="normal or student_t, for parametric and monte_carlo. No default.",
    ),
]
DegreesOption = Annotated[
    int | None,
    typer.Option(
        "--degrees-of-freedom",
        help=(
            "A Student-t's, 3 or more: fewer, a heavier tail. No default; `risky var` "
            "reports what the window's kurtosis implies."
        ),
    ),
]
MeanOption = Annotated[
    str | None,
    typer.Option(
        "--mean",
        help=(
            "A fitted distribution's mean: historical (the default, the window's own) or "
            "zero. Cash earns its stated rate either way."
        ),
    ),
]
CovarianceOption = Annotated[
    str | None,
    typer.Option(
        "--covariance",
        help="A fitted distribution's: ledoit_wolf (the default), sample, oas or ewma.",
    ),
]
EwmaOption = Annotated[
    str | None, typer.Option("--ewma-lambda", help="EWMA's decay. No default.")
]
ScenarioCountOption = Annotated[
    int | None,
    typer.Option(
        "--scenario-count",
        help="How many scenarios monte_carlo or block_bootstrap draws. No default.",
    ),
]
SeedOption = Annotated[
    int | None,
    typer.Option("--seed", help="The draws' seed, PCG64: the same seed, the same draws."),
]
BlockLengthOption = Annotated[
    int | None,
    typer.Option("--block-length", help="block_bootstrap's run of consecutive periods."),
]


def var_model(
    *,
    method: str,
    distribution: str | None,
    degrees_of_freedom: int | None,
    mean: str | None,
    covariance: str | None,
    ewma_lambda: str | None,
    scenario_count: int | None,
    seed: int | None,
    block_length: int | None,
) -> VarModel:
    """The flags as a model, its mean and covariance defaulted where it reads them."""
    from portable_core.optimize.estimate import CovarianceMethod
    from portable_core.services.distributions import Distribution
    from portable_core.services.var_models import MeanMethod, VarMethod, VarModel

    chosen = choice(VarMethod, method, "--method")
    fitted = chosen in (VarMethod.PARAMETRIC, VarMethod.MONTE_CARLO)
    mean_text = mean or (DEFAULT_MEAN if fitted else None)
    covariance_text = covariance or (DEFAULT_COVARIANCE if fitted else None)
    return VarModel(
        method=chosen,
        distribution=(
            None
            if distribution is None
            else choice(Distribution, distribution, "--distribution")
        ),
        degrees_of_freedom=degrees_of_freedom,
        mean=None if mean_text is None else choice(MeanMethod, mean_text, "--mean"),
        mean_default=fitted and mean is None,
        covariance=(
            None
            if covariance_text is None
            else choice(CovarianceMethod, covariance_text, "--covariance")
        ),
        covariance_default=fitted and covariance is None,
        ewma_lambda=number(ewma_lambda, "--ewma-lambda"),
        scenarios=scenario_count,
        seed=seed,
        block_length=block_length,
    )


# ── the layout ───────────────────────────────────────────────────────────────


def method_name(model: VarModel) -> str:
    """The method in the middle of a sentence."""
    return {"monte_carlo": "Monte Carlo", "block_bootstrap": "bootstrap"}.get(
        str(model.method), str(model.method)
    )


def model_notes(model: VarModel, unit: str) -> list[str]:
    """What the method did, beyond the window: nothing to add for historical simulation."""
    from portable_core.services.var_models import MeanMethod, VarMethod

    notes = []
    if model.fitted:
        ewma = "" if model.ewma_lambda is None else f", lambda {model.ewma_lambda}"
        centre = (
            "the book's mean return over the window"
            if model.mean is MeanMethod.HISTORICAL
            else "zero, but for cash at its stated rate"
        )
        notes.append(
            f"Fitted: a distribution, {model.shape_name}, with volatility "
            f"sqrt(w' Sigma w) over one {unit}, from the {model.covariance}{ewma} covariance"
            + (" (the default)" if model.covariance_default else "")
            + f" `po` and `risky vol` estimate, and mean {centre}"
            + (" (the default)." if model.mean_default else ".")
        )
    if model.degrees_of_freedom is not None:
        notes.append(
            "The Student-t is scaled to that volatility, so its degrees of freedom change "
            "the tail's shape and not the variance."
        )
    if model.method is VarMethod.MONTE_CARLO:
        notes.append(
            f"Monte Carlo: {model.scenarios:,} scenarios of every asset together, seed "
            f"{model.seed}, {model.generator}. Every holding here is linear in its price, so "
            "the simulation has an exact answer, the parametric figure: it adds sampling "
            "error to it, and no information."
        )
    if model.method is VarMethod.BLOCK_BOOTSTRAP:
        notes.append(
            f"Block bootstrap: {model.scenarios:,} {unit}s redrawn from the window in runs "
            f"of {model.block_length}, seed {model.seed}, {model.generator}. Over one "
            f"{unit} it stays near the historical figure: it holds no loss the window does "
            "not, and draws the window's first and last few less often."
        )
    return notes


def model_data(model: VarModel) -> dict[str, Any] | None:
    """The distribution fitted, as asked for; null for a method that fits none."""
    if not model.fitted:
        return None
    return {
        "distribution": str(model.distribution),
        "degrees_of_freedom": model.degrees_of_freedom,
        "mean": {"method": str(model.mean), "is_default": model.mean_default},
        "covariance": {
            "method": str(model.covariance),
            "is_default": model.covariance_default,
            "ewma_lambda": model.ewma_lambda,
        },
    }


def simulation_data(model: VarModel) -> dict[str, Any] | None:
    """What was drawn, and how to draw it again; null for a method that draws nothing."""
    if not model.simulated:
        return None
    return {
        "scenarios": model.scenarios,
        "seed": model.seed,
        "generator": model.generator,
        "block_length": model.block_length,
    }


def fit_notes(found: Any, unit: str) -> list[str]:
    """The fitted mean and volatility, and the window's shape beside the one assumed."""
    fit, shape = found.fit, found.shape
    if fit is None or shape is None:
        return []
    notes = [
        f"Over one {unit}: mean {rate(fit.mean)}, volatility {rate(fit.volatility)}"
        + ("" if fit.shrinkage is None else f", shrinkage {fit.shrinkage:.4f}")
        + "."
    ]
    if shape.excess_kurtosis is not None:
        implied = shape.implied_degrees_of_freedom
        notes.append(
            f"The window's own shape: skewness {shape.skewness:.2f}, excess kurtosis "
            f"{shape.excess_kurtosis:.2f}; a normal has zero of each. "
            + (
                f"A Student-t with that kurtosis has {implied:.1f} degrees of freedom."
                if implied is not None
                else "Its tails are no heavier than a normal's."
            )
        )
    return notes
