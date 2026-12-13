### Ex-ante volatility: Risky test history, custom weights, 2025-12-31 (theoretical, annualized)

| Asset | Weight | Volatility | Contribution | Share of risk |
|:---|---:|---:|---:|---:|
| AAPL | 30.00% | 31.62% | 6.63% | 47.19% |
| ACME | 10.00% | 38.18% | 1.12% | 8.00% |
| NEWCO | 5.00% | 59.32% | 73.3 bps | 5.22% |
| T-4.25-2030 | 15.00% | 15.11% | 29.5 bps | 2.10% |
| VTI | 40.00% | 21.59% | 5.26% | 37.49% |
| book | 100.00% | 14.04% | 14.04% | 100.00% |

> Theoretical, ex ante: the book as it stands on its date, measured over its securities' own history, not over any period it was held (PORT-GIPS-I11). Supplemental information, never linked to a track record (PORT-GIPS-J04), and not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01).
> Volatility: sqrt(w' Sigma w), annualized x sqrt(12) from monthly returns; 4.05% over one month. Each asset's contribution is w_i (Sigma w)_i / sigma, and the contributions sum to the book's volatility.
> Covariance: ledoit_wolf (the default), shrinkage 0.1543646823634576347999796812676049, from 36 monthly total returns, 2023-01-31 to 2025-12-31, in Risky test history, custom weights: monthly total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close; computed in Decimal, the same as `po` estimates it.
> Sample: 36 months, at least the 24 any volatility is estimated from.

### Correlations of the assets with variance, monthly

| Asset | AAPL | ACME | NEWCO | T-4.25-2030 | VTI |
|:---|---:|---:|---:|---:|---:|
| AAPL | 1.00 | 0.11 | -0.09 | -0.06 | 0.03 |
| ACME | 0.11 | 1.00 | 0.18 | -0.01 | -0.14 |
| NEWCO | -0.09 | 0.18 | 1.00 | 0.06 | 0.06 |
| T-4.25-2030 | -0.06 | -0.01 | 0.06 | 1.00 | -0.01 |
| VTI | 0.03 | -0.14 | 0.06 | -0.01 | 1.00 |
