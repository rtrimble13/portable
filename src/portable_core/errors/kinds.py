"""The error categories, one per exit code.

Raise the most specific class that fits and give it a stable ``code``. The
module-level constants below name every code `portable` currently raises, so
that ``pt introspect`` can publish them and a test can assert none is a
duplicate.
"""

from __future__ import annotations

from typing import Final

from portable_core.errors.base import ExitCode, PortableError


class UsageError(PortableError):
    """The command was invoked wrongly. Exit 2."""

    exit_code = ExitCode.USAGE
    code = "PT-E-USAGE"


class PortfolioFileError(PortableError):
    """The `.port` file is missing, locked, corrupt, or the wrong version. Exit 3."""

    exit_code = ExitCode.PORTFOLIO
    code = "PT-E-PORTFOLIO"


class ValidationError(PortableError):
    """An invariant was broken, or the request cannot be satisfied honestly. Exit 4.

    This is the "fail loudly on ambiguity" class (``CLAUDE.md`` invariant 9).
    Unmatched lots, a fractional share the account cannot hold, a missing rate
    schedule, a relief-method conflict -- each stops here rather than guessing.
    """

    exit_code = ExitCode.VALIDATION
    code = "PT-E-VALIDATION"


class DataUnavailableError(PortableError):
    """Required data could not be obtained, or is stale beyond tolerance. Exit 5."""

    exit_code = ExitCode.DATA_UNAVAILABLE
    code = "PT-E-DATA-UNAVAILABLE"


class ReconciliationBreakError(PortableError):
    """Holdings or cash disagree with an external extract beyond tolerance. Exit 6."""

    exit_code = ExitCode.RECONCILIATION
    code = "PT-E-RECONCILE-BREAK"


class GipsRefusalError(ValidationError):
    """A refusal that ``docs/gips-standard.md`` requires. Exit 4.

    A distinct class because these refusals are not `portable`'s judgement --
    they are the standard's, and the requirement ID belongs in the context so
    the user can look it up. Where GIPS says "refuse rather than warn"
    (``PORT-GIPS-G01``) or "a missing definition is an error, not a zero"
    (``PORT-GIPS-B03``), this is what that looks like at the boundary.
    """

    code = "PT-E-GIPS"

    def __init__(self, message: str, *, requirement: str, **kwargs: object) -> None:
        super().__init__(message, requirement=requirement, **kwargs)  # type: ignore[arg-type]


# ── The stable code registry ─────────────────────────────────────────────────
# Every code `portable` raises, named once. `pt introspect` publishes this and
# `tests/unit/test_error_codes.py` asserts the values are unique -- a duplicated
# code is a script somewhere branching on the wrong failure.

E_USAGE: Final = "PT-E-USAGE"
E_PORTFOLIO_NOT_FOUND: Final = "PT-E-PORTFOLIO-NOT-FOUND"
E_PORTFOLIO_EXISTS: Final = "PT-E-PORTFOLIO-EXISTS"
E_CLONE_DIVERGED: Final = "PT-E-CLONE-DIVERGED"
E_PORTFOLIO_LOCKED: Final = "PT-E-PORTFOLIO-LOCKED"
E_PORTFOLIO_CORRUPT: Final = "PT-E-PORTFOLIO-CORRUPT"
E_SCHEMA_TOO_NEW: Final = "PT-E-SCHEMA-TOO-NEW"
E_SCHEMA_TOO_OLD: Final = "PT-E-SCHEMA-TOO-OLD"
E_MIGRATION_FAILED: Final = "PT-E-MIGRATION-FAILED"
E_MIGRATION_BLOCKED: Final = "PT-E-MIGRATION-BLOCKED"

E_LEDGER_IMMUTABLE: Final = "PT-E-LEDGER-IMMUTABLE"
E_ACCOUNT_NOT_FOUND: Final = "PT-E-ACCOUNT-NOT-FOUND"
E_ACCOUNT_CLOSED: Final = "PT-E-ACCOUNT-CLOSED"
E_INSTRUMENT_NOT_FOUND: Final = "PT-E-INSTRUMENT-NOT-FOUND"
E_INSTRUMENT_AMBIGUOUS: Final = "PT-E-INSTRUMENT-AMBIGUOUS"
E_POSITION_NOT_FOUND: Final = "PT-E-POSITION-NOT-FOUND"
E_POSITION_CLOSED: Final = "PT-E-POSITION-CLOSED"
#: ADR 0038. Opening one direction in an account that holds the other: a
#: short sale against a long holding (a constructive sale, IRC §1259), or a
#: buy against a short one (a cover).
E_POSITION_DIRECTION: Final = "PT-E-POSITION-DIRECTION"

E_LOT_UNMATCHED: Final = "PT-E-LOT-UNMATCHED"
E_LOT_INSUFFICIENT: Final = "PT-E-LOT-INSUFFICIENT"
E_LOT_SELECTION_INVALID: Final = "PT-E-LOT-SELECTION-INVALID"
#: ADR 0036. A designation written before schema 10 names lot ids, and its
#: meaning has not been recorded or not yet decided by the owner.
E_LOT_DESIGNATION_UNRESOLVED: Final = "PT-E-LOT-DESIGNATION-UNRESOLVED"
#: ADR 0037, answer 2. A designation written before a wash-sale split divided
#: the lot it names: which of the parts was meant is the owner's to say.
E_LOT_DESIGNATION_DIVIDED: Final = "PT-E-LOT-DESIGNATION-DIVIDED"
#: ADR 0036. A recorded designation is decided once and never changed.
E_DESIGNATION_IMMUTABLE: Final = "PT-E-DESIGNATION-IMMUTABLE"
#: ADR 0038. An option event `portable` cannot yet treat correctly, refused
#: rather than approximated: a long put's exercise.
E_OPTION_UNSUPPORTED: Final = "PT-E-OPTION-UNSUPPORTED"
#: ADR 0041. A short position in a bond, which nothing here models.
E_BOND_UNSUPPORTED: Final = "PT-E-BOND-UNSUPPORTED"
#: ADR 0041 §1. A bond quantity that is not a whole number of bonds.
E_BOND_DENOMINATION: Final = "PT-E-BOND-DENOMINATION"
#: ADR 0041 §2. A bond trade that does not state the accrued interest it exchanges.
E_ACCRUED_INTEREST_REQUIRED: Final = "PT-E-ACCRUED-INTEREST-REQUIRED"
#: ADR 0041 §3. A bond whose accrued interest cannot be computed on a date.
E_ACCRUAL_UNAVAILABLE: Final = "PT-E-ACCRUAL-UNAVAILABLE"
#: ADR 0041 §3. A coupon a bond was held for, which no ledger row records.
E_COUPON_UNRECORDED: Final = "PT-E-COUPON-UNRECORDED"
#: ADR 0038. An option lifecycle row whose shape replay cannot derive from:
#: an assignment recorded on the underlier, as rows were before ADR 0038.
E_OPTION_ROW_INVALID: Final = "PT-E-OPTION-ROW-INVALID"
#: ADR 0039. A return of capital whose entitled shares cannot be settled from
#: the ledger: none held before its ex-date, or some disposed of between its
#: ex-date and its pay-date.
E_ROC_ENTITLEMENT: Final = "PT-E-ROC-ENTITLEMENT"
E_TAX_METHOD_CONFLICT: Final = "PT-E-TAX-METHOD-CONFLICT"
E_TAX_NO_RATE_SCHEDULE: Final = "PT-E-TAX-NO-RATE-SCHEDULE"
#: ADR 0048. No allocation policy is in force on the date: drift is judged
#: against a stated target or not at all, never against a zero.
E_ALLOCATION_NO_POLICY: Final = "PT-E-ALLOCATION-NO-POLICY"
#: ADR 0048, answer 4. A holding cannot be valued, so every weight is unknown.
E_ALLOCATION_UNPRICED: Final = "PT-E-ALLOCATION-UNPRICED"
#: ADR 0048. A classification's weights, or a policy's targets, that do not sum
#: to exactly 1, or a weight or band outside 0 to 1.
E_ALLOCATION_WEIGHTS: Final = "PT-E-ALLOCATION-WEIGHTS"
#: ADR 0048. A class named that the portfolio does not have.
E_ALLOCATION_UNKNOWN_CLASS: Final = "PT-E-ALLOCATION-UNKNOWN-CLASS"
#: ADR 0050. An index definition that cannot be built: no methodology or
#: membership on the base date, weights that do not sum to 1, a weight a
#: method does not take, a security named that the file does not hold.
E_INDEX_DEFINITION: Final = "PT-E-INDEX-DEFINITION"
#: ADR 0050 §5. A member with no close on a trading day of the index.
E_INDEX_CLOSE_MISSING: Final = "PT-E-INDEX-CLOSE-MISSING"
#: ADR 0050 §5. A member that stops trading, merges or spins off, with no
#: security event declaring what it became.
E_INDEX_EVENT_UNDECLARED: Final = "PT-E-INDEX-EVENT-UNDECLARED"
#: ADR 0050, answer 3. A member with no declared distribution schedule.
E_INDEX_NO_SCHEDULE: Final = "PT-E-INDEX-NO-SCHEDULE"
#: ADR 0050, answer 3. A gap between dividends longer than the declared
#: schedule allows, or a dividend from a declared non-payer.
E_INDEX_DIVIDEND_GAP: Final = "PT-E-INDEX-DIVIDEND-GAP"
#: ADR 0050 §6. A `cap` member with no market cap on a rebalance date.
E_INDEX_CAP_MISSING: Final = "PT-E-INDEX-CAP-MISSING"
#: ADR 0050 §6. Two securities of one issuer in one membership.
E_INDEX_ONE_ISSUER: Final = "PT-E-INDEX-ONE-ISSUER"
#: ADR 0050. A refresh that would change an input a level was built from,
#: without --restate.
E_INDEX_RESTATEMENT: Final = "PT-E-INDEX-RESTATEMENT"
#: ADR 0050. Levels asked for from a file not built, or built from inputs
#: that have changed since.
E_INDEX_NOT_BUILT: Final = "PT-E-INDEX-NOT-BUILT"
#: ADR 0050, phase 3. An import that would change a benchmark level, or a
#: composition, already copied into the portfolio, without --restate; or a
#: level the portfolio holds that the index no longer has.
E_BENCHMARK_RESTATEMENT: Final = "PT-E-BENCHMARK-RESTATEMENT"
#: ADR 0050, phase 3. An assignment that cannot be made: a benchmark the
#: portfolio does not hold, one with no levels before the date, a price-only
#: series, or a second benchmark on one date.
E_BENCHMARK_ASSIGNMENT: Final = "PT-E-BENCHMARK-ASSIGNMENT"
#: ADR 0050, phase 3, decision 3. A benchmark with no level at a period's
#: start or end, so the period has no benchmark return.
E_BENCHMARK_LEVEL_MISSING: Final = "PT-E-BENCHMARK-LEVEL-MISSING"
#: ADR 0050, phase 3. An account's return, set beside no benchmark: a
#: benchmark is assigned to the portfolio, not to an account.
E_BENCHMARK_PORTFOLIO_ONLY: Final = "PT-E-BENCHMARK-PORTFOLIO-ONLY"
#: ADR 0051. Fewer than 36 consecutive whole, measured months, so no
#: three-year figure (PORT-GIPS-F02).
E_RISK_TOO_FEW_MONTHS: Final = "PT-E-RISK-TOO-FEW-MONTHS"
#: ADR 0051, PORT-GIPS-F03. A risk figure's portfolio and benchmark series
#: read at different periodicities or over different periods.
E_GIPS_RISK_PERIODICITY: Final = "PT-E-GIPS-RISK-PERIODICITY"
#: ADR 0051, phase 2. A Sharpe ratio over days with no risk-free rate
#: assigned: null, never computed over 0%.
E_RISK_NO_RISK_FREE: Final = "PT-E-RISK-NO-RISK-FREE"
#: ADR 0051, phase 2. A risk-free assignment that cannot be made.
E_RISK_FREE_ASSIGNMENT: Final = "PT-E-RISK-FREE-ASSIGNMENT"
#: ADR 0051, phase 2. Excess returns that do not vary, so no ratio is defined.
E_RISK_SHARPE_UNDEFINED: Final = "PT-E-RISK-SHARPE-UNDEFINED"
#: A relative figure over a month with a day at Cash (0%): no comparison (ADR 0054 §1).
E_RISK_BENCHMARK_DEFAULT: Final = "PT-E-RISK-BENCHMARK-DEFAULT"
#: Capture over months of a kind the benchmark never had (ADR 0054 §4).
E_RISK_NO_UP_MONTHS: Final = "PT-E-RISK-NO-UP-MONTHS"
E_RISK_NO_DOWN_MONTHS: Final = "PT-E-RISK-NO-DOWN-MONTHS"
#: An information ratio over a tracking error of zero (ADR 0054 §3).
E_RISK_INFORMATION_RATIO_UNDEFINED: Final = "PT-E-RISK-INFORMATION-RATIO-UNDEFINED"
#: A beta over a benchmark whose excess returns do not vary (ADR 0065 §2).
E_RISK_BETA_UNDEFINED: Final = "PT-E-RISK-BETA-UNDEFINED"
#: A Treynor ratio over a beta of zero or below, where it ranks nothing (ADR 0065 §3).
E_RISK_TREYNOR_UNDEFINED: Final = "PT-E-RISK-TREYNOR-UNDEFINED"
#: A Sortino ratio with no month below the risk-free rate (ADR 0065 §5).
E_RISK_SORTINO_UNDEFINED: Final = "PT-E-RISK-SORTINO-UNDEFINED"
#: A Calmar ratio over a drawdown of zero (ADR 0065 §6).
E_RISK_CALMAR_UNDEFINED: Final = "PT-E-RISK-CALMAR-UNDEFINED"
#: ADR 0053 §4. A dividend in a taxable account whose qualified status is not
#: recorded: its tax is unknown, and is never assumed.
E_AFTER_TAX_DIVIDEND_UNDECLARED: Final = "PT-E-AFTER-TAX-DIVIDEND-UNDECLARED"
#: ADR 0053 §4. Interest on an instrument whose federal or state exemption is
#: not declared: a Treasury's or a municipal bond's would be overtaxed.
E_AFTER_TAX_INTEREST_UNDECLARED: Final = "PT-E-AFTER-TAX-INTEREST-UNDECLARED"
#: ADR 0053 §3. A liquidation value that cannot be stated: an instrument with
#: no market price, a lot with no basis, securities moved in kind, or a
#: return estimated over unpriced days.
E_AFTER_TAX_NOT_LIQUIDATED: Final = "PT-E-AFTER-TAX-NOT-LIQUIDATED"

E_CASH_INSUFFICIENT: Final = "PT-E-CASH-INSUFFICIENT"
E_CASH_NOT_CONSERVED: Final = "PT-E-CASH-NOT-CONSERVED"
E_FRACTIONAL_SHARE: Final = "PT-E-FRACTIONAL-SHARE"
E_FEE_CLASS_MISSING: Final = "PT-E-FEE-CLASS-MISSING"
E_WITHHOLDING_INVALID: Final = "PT-E-WITHHOLDING-INVALID"
E_DUPLICATE_REF: Final = "PT-E-DUPLICATE-REF"
E_INVARIANT_BROKEN: Final = "PT-E-INVARIANT-BROKEN"
E_REPLAY_MISMATCH: Final = "PT-E-REPLAY-MISMATCH"
#: A stored valuation snapshot that no longer re-derives from the ledger and
#: the prices it recorded. The remedy is `pt value`, not `pt rebuild` (ADR 0024).
E_SNAPSHOT_STALE: Final = "PT-E-SNAPSHOT-STALE"
#: ADR 0040 §2. A day a return needs has no stored valuation snapshot.
E_SNAPSHOT_MISSING: Final = "PT-E-SNAPSHOT-MISSING"
#: ADR 0040 §4. A sub-period whose denominator is not positive.
E_RETURN_UNDEFINED: Final = "PT-E-RETURN-UNDEFINED"
#: ADR 0031, ADR 0040. An unresolved statement line blocks returns from its date.
E_RETURN_BLOCKED: Final = "PT-E-RETURN-BLOCKED"
#: ADR 0040 §12. A trade for cash in an instrument valued at zero.
E_RETURN_UNPRICED_TRADE: Final = "PT-E-RETURN-UNPRICED-TRADE"
#: ADR 0040 §8, PORT-GIPS-D05. A cash fee classed as a fund's embedded expense.
E_FEE_EMBEDDED_IN_CASH: Final = "PT-E-FEE-EMBEDDED-IN-CASH"
#: ADR 0045 §4, PORT-GIPS-H06. A return across days with nothing held, which
#: would link one track record to the next.
E_RETURN_BREAK: Final = "PT-E-RETURN-BREAK"
#: ADR 0045 §4, PORT-GIPS-H06. A period in which nothing was held at all: it
#: has no return, which is not a return of zero.
E_RETURN_NOTHING_HELD: Final = "PT-E-RETURN-NOTHING-HELD"
#: ADR 0045 §5. A cumulative return of -100% or below has no annualised
#: figure: there is no rate that compounds to nothing.
E_RETURN_TOTAL_LOSS: Final = "PT-E-RETURN-TOTAL-LOSS"
#: ADR 0045 §2, PORT-GIPS-A04. A fiscal year end that is not the last day of
#: a month.
E_FISCAL_YEAR_END: Final = "PT-E-FISCAL-YEAR-END"
#: ADR 0044 §1. A holding that cannot be estimated: no price, fill or
#: reinvestment on or before the day, or distributions that take its carried
#: price to zero.
E_ESTIMATE_UNAVAILABLE: Final = "PT-E-ESTIMATE-UNAVAILABLE"
#: ADR 0044 §1. A carried price across a split, spinoff, merger, stock
#: dividend or delisting of the instrument: unadjusted, it is the wrong price.
E_ESTIMATE_ACROSS_ACTION: Final = "PT-E-ESTIMATE-ACROSS-ACTION"
#: ADR 0044 §4. A day on which more than `--estimate` of the value is
#: carried, or whose value is not positive, so that no share is defined.
E_ESTIMATE_LIMIT: Final = "PT-E-ESTIMATE-LIMIT"
#: ADR 0045 §2. A fixed-length period the track record does not cover all of:
#: its figure over fewer days would be a different number under its label.
E_PERIOD_OUTSIDE_RECORD: Final = "PT-E-PERIOD-OUTSIDE-RECORD"
#: ADR 0046 §2. The money-weighted solve found no rate in its bracket (none,
#: or more than one), or did not converge within its steps.
E_MWR_NO_CONVERGENCE: Final = "PT-E-MWR-NO-CONVERGENCE"
#: ADR 0046 §3, PORT-GIPS-C04. Compounded at the rate found, the balance falls
#: below zero before the end, so the rate cannot be shown to be the only one.
E_MWR_NOT_UNIQUE: Final = "PT-E-MWR-NOT-UNIQUE"
#: An effective-dated config row that would change a figure already recorded,
#: offered without `--restate` (ADR 0025).
E_RESTATES_HISTORY: Final = "PT-E-RESTATES-HISTORY"

E_PRICE_MISSING: Final = "PT-E-PRICE-MISSING"
E_PRICE_STALE: Final = "PT-E-PRICE-STALE"
#: Two sources give one instrument different prices for the same day, and
#: nobody has said which is right (ADR 0029).
E_PRICE_CONFLICT: Final = "PT-E-PRICE-CONFLICT"
E_PROVIDER_UNAVAILABLE: Final = "PT-E-PROVIDER-UNAVAILABLE"
E_PROVIDER_CAPABILITY: Final = "PT-E-PROVIDER-CAPABILITY"
E_OFFLINE_CACHE_MISS: Final = "PT-E-OFFLINE-CACHE-MISS"

E_RECONCILE_BREAK: Final = "PT-E-RECONCILE-BREAK"

# Broker import (ADRs 0012, 0018)
E_IMPORT_SOURCE_INVALID: Final = "PT-E-IMPORT-SOURCE"
E_IMPORT_COLUMN_MISSING: Final = "PT-E-IMPORT-COLUMN"
E_ACTIVITY_UNMAPPED: Final = "PT-E-ACTIVITY-UNMAPPED"
E_INSTRUMENT_UNMAPPED: Final = "PT-E-INSTRUMENT-UNMAPPED"
E_BASIS_SOURCE_INVALID: Final = "PT-E-BASIS-SOURCE-INVALID"
E_IMPORT_CAPABILITY: Final = "PT-E-IMPORT-CAPABILITY"

# Refusals the performance standard requires. See docs/gips-standard.md.
E_GIPS_NO_FLOW_POLICY: Final = "PT-E-GIPS-NO-FLOW-POLICY"
E_GIPS_PRICE_ONLY_BENCHMARK: Final = "PT-E-GIPS-PRICE-ONLY-BENCHMARK"
E_GIPS_ANNUALIZE_SUB_YEAR: Final = "PT-E-GIPS-ANNUALIZE-SUB-YEAR"
E_GIPS_MWR_ALONE: Final = "PT-E-GIPS-MWR-ALONE"
E_GIPS_ADJUSTED_PRICE: Final = "PT-E-GIPS-ADJUSTED-PRICE"
E_GIPS_THEORETICAL_LINK: Final = "PT-E-GIPS-THEORETICAL-LINK"
#: ADR 0040 §6, PORT-GIPS-A03, B03. A gap Modified Dietz may not bridge.
E_GIPS_VALUATION_GAP: Final = "PT-E-GIPS-VALUATION-GAP"

#: ADR 0061 §6: an optimization `po` will not report. Each names its reason.
E_OPT_INPUT: Final = "PT-E-OPT-INPUT"
E_OPT_INFEASIBLE: Final = "PT-E-OPT-INFEASIBLE"
E_OPT_UNBOUNDED: Final = "PT-E-OPT-UNBOUNDED"
E_OPT_UNCONVERGED: Final = "PT-E-OPT-UNCONVERGED"
E_OPT_CONSTRAINT_VIOLATED: Final = "PT-E-OPT-CONSTRAINT-VIOLATED"
#: ADR 0061, the tax model's scale: a solve called optimal that its own bound,
#: or a point checked here, shows is not.
E_OPT_NOT_OPTIMAL: Final = "PT-E-OPT-NOT-OPTIMAL"
#: ADR 0061 §6, issue #15: a proposal whose replay and own estimate disagree.
E_PROPOSAL_DISAGREES: Final = "PT-E-PROPOSAL-DISAGREES"

#: ADR 0067 §7-§8: what `risky` will not measure. `pert`'s are PT-E-RISK-*.
#: A sample shorter than the estimator's stated minimum: refused, not estimated.
E_RISKY_SHORT_SAMPLE: Final = "PT-E-RISKY-SHORT-SAMPLE"
#: An instrument a linear weight would misstate (an option): refused until it
#: is revalued under every scenario (#24).
E_RISKY_UNSUPPORTED_INSTRUMENT: Final = "PT-E-RISKY-UNSUPPORTED-INSTRUMENT"

#: ADR 0068: what `spend` will not compute. A plan file it cannot read, or
#: that states something it cannot honour.
E_SPEND_PLAN: Final = "PT-E-SPEND-PLAN"
#: ADR 0068 §5: the plan states no d, or no source for it. There is no default.
E_SPEND_NO_RATE: Final = "PT-E-SPEND-NO-RATE"
#: ADR 0068 §6: the date asked for is before the plan's start or after its year T.
E_SPEND_OUTSIDE_PLAN: Final = "PT-E-SPEND-OUTSIDE-PLAN"
#: ADR 0068 §10: a holding the plan cannot place in the sleeve or the ladder:
#: unclassified, or of a class the plan names for neither.
E_SPEND_UNASSIGNED: Final = "PT-E-SPEND-UNASSIGNED"
#: ADR 0068 §10: a holding with no price, or a stale one, so the sleeve has no value.
E_SPEND_UNPRICED: Final = "PT-E-SPEND-UNPRICED"
#: ADR 0068 §6: amounts stated in another month's dollars, and no price level to
#: bring them to the date asked for.
E_SPEND_PRICE_LEVEL: Final = "PT-E-SPEND-PRICE-LEVEL"
#: ADR 0068 §10: an input file whose hash is not the one the plan names.
E_SPEND_INPUT_CHANGED: Final = "PT-E-SPEND-INPUT-CHANGED"

#: Every code above, for `pt introspect` and for the uniqueness test.
ERROR_CODES: Final[tuple[str, ...]] = (
    E_USAGE,
    E_PORTFOLIO_NOT_FOUND,
    E_PORTFOLIO_EXISTS,
    E_CLONE_DIVERGED,
    E_PORTFOLIO_LOCKED,
    E_PORTFOLIO_CORRUPT,
    E_SCHEMA_TOO_NEW,
    E_SCHEMA_TOO_OLD,
    E_MIGRATION_FAILED,
    E_MIGRATION_BLOCKED,
    E_LEDGER_IMMUTABLE,
    E_ACCOUNT_NOT_FOUND,
    E_ACCOUNT_CLOSED,
    E_INSTRUMENT_NOT_FOUND,
    E_INSTRUMENT_AMBIGUOUS,
    E_POSITION_NOT_FOUND,
    E_POSITION_CLOSED,
    E_POSITION_DIRECTION,
    E_LOT_UNMATCHED,
    E_LOT_INSUFFICIENT,
    E_LOT_SELECTION_INVALID,
    E_LOT_DESIGNATION_UNRESOLVED,
    E_LOT_DESIGNATION_DIVIDED,
    E_DESIGNATION_IMMUTABLE,
    E_OPTION_UNSUPPORTED,
    E_BOND_UNSUPPORTED,
    E_BOND_DENOMINATION,
    E_ACCRUED_INTEREST_REQUIRED,
    E_ACCRUAL_UNAVAILABLE,
    E_COUPON_UNRECORDED,
    E_OPTION_ROW_INVALID,
    E_ROC_ENTITLEMENT,
    E_TAX_METHOD_CONFLICT,
    E_TAX_NO_RATE_SCHEDULE,
    E_ALLOCATION_NO_POLICY,
    E_ALLOCATION_UNPRICED,
    E_ALLOCATION_WEIGHTS,
    E_ALLOCATION_UNKNOWN_CLASS,
    E_INDEX_DEFINITION,
    E_INDEX_CLOSE_MISSING,
    E_INDEX_EVENT_UNDECLARED,
    E_INDEX_NO_SCHEDULE,
    E_INDEX_DIVIDEND_GAP,
    E_INDEX_CAP_MISSING,
    E_INDEX_ONE_ISSUER,
    E_INDEX_RESTATEMENT,
    E_INDEX_NOT_BUILT,
    E_BENCHMARK_RESTATEMENT,
    E_BENCHMARK_ASSIGNMENT,
    E_BENCHMARK_LEVEL_MISSING,
    E_BENCHMARK_PORTFOLIO_ONLY,
    E_RISK_TOO_FEW_MONTHS,
    E_GIPS_RISK_PERIODICITY,
    E_RISK_NO_RISK_FREE,
    E_RISK_FREE_ASSIGNMENT,
    E_RISK_SHARPE_UNDEFINED,
    E_RISK_BENCHMARK_DEFAULT,
    E_RISK_NO_UP_MONTHS,
    E_RISK_NO_DOWN_MONTHS,
    E_RISK_INFORMATION_RATIO_UNDEFINED,
    E_RISK_BETA_UNDEFINED,
    E_RISK_TREYNOR_UNDEFINED,
    E_RISK_SORTINO_UNDEFINED,
    E_RISK_CALMAR_UNDEFINED,
    E_OPT_INPUT,
    E_OPT_INFEASIBLE,
    E_OPT_UNBOUNDED,
    E_OPT_UNCONVERGED,
    E_OPT_CONSTRAINT_VIOLATED,
    E_OPT_NOT_OPTIMAL,
    E_PROPOSAL_DISAGREES,
    E_RISKY_SHORT_SAMPLE,
    E_RISKY_UNSUPPORTED_INSTRUMENT,
    E_SPEND_PLAN,
    E_SPEND_NO_RATE,
    E_SPEND_OUTSIDE_PLAN,
    E_SPEND_UNASSIGNED,
    E_SPEND_UNPRICED,
    E_SPEND_PRICE_LEVEL,
    E_SPEND_INPUT_CHANGED,
    E_AFTER_TAX_DIVIDEND_UNDECLARED,
    E_AFTER_TAX_INTEREST_UNDECLARED,
    E_AFTER_TAX_NOT_LIQUIDATED,
    E_CASH_INSUFFICIENT,
    E_CASH_NOT_CONSERVED,
    E_FRACTIONAL_SHARE,
    E_FEE_CLASS_MISSING,
    E_WITHHOLDING_INVALID,
    E_DUPLICATE_REF,
    E_INVARIANT_BROKEN,
    E_REPLAY_MISMATCH,
    E_SNAPSHOT_STALE,
    E_SNAPSHOT_MISSING,
    E_RETURN_UNDEFINED,
    E_RETURN_BLOCKED,
    E_RETURN_UNPRICED_TRADE,
    E_FEE_EMBEDDED_IN_CASH,
    E_RETURN_BREAK,
    E_RETURN_NOTHING_HELD,
    E_RETURN_TOTAL_LOSS,
    E_FISCAL_YEAR_END,
    E_PERIOD_OUTSIDE_RECORD,
    E_MWR_NO_CONVERGENCE,
    E_MWR_NOT_UNIQUE,
    E_ESTIMATE_UNAVAILABLE,
    E_ESTIMATE_ACROSS_ACTION,
    E_ESTIMATE_LIMIT,
    E_RESTATES_HISTORY,
    E_PRICE_MISSING,
    E_PRICE_STALE,
    E_PRICE_CONFLICT,
    E_PROVIDER_UNAVAILABLE,
    E_PROVIDER_CAPABILITY,
    E_OFFLINE_CACHE_MISS,
    E_RECONCILE_BREAK,
    E_IMPORT_SOURCE_INVALID,
    E_IMPORT_COLUMN_MISSING,
    E_ACTIVITY_UNMAPPED,
    E_INSTRUMENT_UNMAPPED,
    E_BASIS_SOURCE_INVALID,
    E_IMPORT_CAPABILITY,
    E_GIPS_NO_FLOW_POLICY,
    E_GIPS_PRICE_ONLY_BENCHMARK,
    E_GIPS_ANNUALIZE_SUB_YEAR,
    E_GIPS_MWR_ALONE,
    E_GIPS_ADJUSTED_PRICE,
    E_GIPS_THEORETICAL_LINK,
    E_GIPS_VALUATION_GAP,
)
