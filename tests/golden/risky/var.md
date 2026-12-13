### Historical VaR and CVaR: Sample Portfolio, 2025-12-31 (theoretical, daily)

| Confidence | Tail | VaR | CVaR | VaR ($) | CVaR ($) | Measure |
|---:|---:|---:|---:|---:|---:|:---|
| 95.00% | 25.00 | 73.7 bps | 98.4 bps | 6,043.82 | 8,068.78 | One-session 95% historical VaR, 500 sessions to 2025-12-31 |
| 99.00% | 5.00 | 1.22% | 1.35% | 10,000.04 | 11,058.43 | One-session 99% historical VaR, 500 sessions to 2025-12-31 |

> Theoretical, ex ante: the book as it stands on its date, measured over its securities' own history, not over any period it was held (PORT-GIPS-I11). Supplemental information, never linked to a track record (PORT-GIPS-J04), and not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01).
> Historical simulation: the book's weights on 2025-12-31 revalued under each of 500 daily total returns, 2024-02-01 to 2025-12-31, in Risky test history, custom weights: daily total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close (the default window).
> Horizon: one session. Nothing is scaled by the square root of time, which would assume independent, identically distributed returns.
> VaR is the loss that ceil(a T) of the periods do not exceed; CVaR is the mean of the worst (1 - a) T, the last by its fraction: the definitions `po` reports CVaR by. A positive figure is a loss.
> Each tail holds at least 5 losses, or the confidence is refused.
> Over the window the book's largest loss in one session was 1.50%, and its largest gain 1.60%.
> Cash is riskless, at 4.00% a year as stated: each session earns it times the days since the session before, over 365.
> Dollars: each fraction times the book's market value on its date, 819,681.51, to the cent.
