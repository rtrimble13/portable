### Monte Carlo VaR and CVaR: Sample Portfolio, 2025-12-31 (theoretical, daily)

| Confidence | Tail | VaR | CVaR | VaR ($) | CVaR ($) | Exact VaR | Exact CVaR | Measure |
|---:|---:|---:|---:|---:|---:|---:|---:|:---|
| 95.00% | 25.00 | 65.9 bps | 1.05% | 5,403.43 | 8,583.18 | 69.5 bps | 1.04% | One-session 95% Monte Carlo VaR (Student-t, 5 degrees of freedom; 2,000 scenarios, seed 7), 500 sessions to 2025-12-31 |
| 99.00% | 5.00 | 1.25% | 1.75% | 10,218.44 | 14,382.84 | 1.22% | 1.65% | One-session 99% Monte Carlo VaR (Student-t, 5 degrees of freedom; 2,000 scenarios, seed 7), 500 sessions to 2025-12-31 |

> Theoretical, ex ante: the book as it stands on its date, measured over its securities' own history, not over any period it was held (PORT-GIPS-I11). Supplemental information, never linked to a track record (PORT-GIPS-J04), and not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01).
> Window: the book's weights on 2025-12-31 revalued under each of 500 daily total returns, 2024-02-01 to 2025-12-31, in Risky test history, custom weights: daily total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close (the default window).
> Fitted: a distribution, Student-t, 5 degrees of freedom, with volatility sqrt(w' Sigma w) over one session, from the ledoit_wolf covariance (the default) `po` and `risky vol` estimate, and mean the book's mean return over the window (the default).
> The Student-t is scaled to that volatility, so its degrees of freedom change the tail's shape and not the variance.
> Monte Carlo: 2,000 scenarios of every asset together, seed 7, PCG64. Every holding here is linear in its price, so the simulation has an exact answer, the parametric figure: it adds sampling error to it, and no information.
> Over one session: mean 9.1 bps, volatility 50.4 bps, shrinkage 0.0203.
> The window's own shape: skewness -0.05, excess kurtosis 0.24; a normal has zero of each. A Student-t with that kurtosis has 28.9 degrees of freedom.
> Horizon: one session. Nothing is scaled by the square root of time, which would assume independent, identically distributed returns.
> VaR is the loss that ceil(a T) of the scenarios do not exceed; CVaR is the mean of the worst (1 - a) T, the last by its fraction: the definitions `po` reports CVaR by. A positive figure is a loss.
> Each tail of the window holds at least 5 losses, or the confidence is refused.
> Over the window the book's largest loss in one session was 1.50%, and its largest gain 1.60%.
> Cash is riskless, at 4.00% a year as stated: each session earns it times the days since the session before, over 365.
> Dollars: each fraction times the book's market value on its date, 819,681.51, to the cent.
