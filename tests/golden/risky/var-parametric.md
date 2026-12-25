### Parametric VaR and CVaR: Sample Portfolio, 2025-12-31 (theoretical, daily)

| Confidence | Tail | VaR | CVaR | VaR ($) | CVaR ($) | Measure |
|---:|---:|---:|---:|---:|---:|:---|
| 95.00% | 25.00 | 73.7 bps | 94.8 bps | 6,044.09 | 7,769.57 | One-session 95% parametric VaR (normal), 500 sessions to 2025-12-31 |
| 99.00% | 5.00 | 1.08% | 1.25% | 8,858.21 | 10,257.50 | One-session 99% parametric VaR (normal), 500 sessions to 2025-12-31 |

> Theoretical, ex ante: the book as it stands on its date, measured over its securities' own history, not over any period it was held (PORT-GIPS-I11). Supplemental information, never linked to a track record (PORT-GIPS-J04), and not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01).
> Window: the book's weights on 2025-12-31 revalued under each of 500 daily total returns, 2024-02-01 to 2025-12-31, in Risky test history, custom weights: daily total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close (the default window).
> Fitted: a distribution, normal, with volatility sqrt(w' Sigma w) over one session, from the ledoit_wolf covariance (the default) `po` and `risky vol` estimate, and mean the book's mean return over the window (the default).
> Over one session: mean 9.1 bps, volatility 50.4 bps, shrinkage 0.0203.
> The window's own shape: skewness -0.05, excess kurtosis 0.24; a normal has zero of each. A Student-t with that kurtosis has 28.9 degrees of freedom.
> Horizon: one session. Nothing is scaled by the square root of time, which would assume independent, identically distributed returns.
> VaR is the fitted distribution's loss at the confidence, and CVaR its mean loss beyond it, in closed form. A positive figure is a loss.
> Each tail of the window holds at least 5 losses, or the confidence is refused.
> Over the window the book's largest loss in one session was 1.50%, and its largest gain 1.60%.
> Cash is riskless, at 4.00% a year as stated: each session earns it times the days since the session before, over 365.
> Dollars: each fraction times the book's market value on its date, 819,681.51, to the cent.
