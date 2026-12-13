### Target beside the book: Example model portfolio, custom weights, 2025-12-31 (theoretical, ex ante)

| Asset | Current | Target | Change |
|:---|---:|---:|---:|
| ALFA | 35.00% | 0.0 bps | -35.00% |
| BRAV | 25.00% | 0.0 bps | -25.00% |
| CHAR | 20.00% | -0.0 bps | -20.00% |
| ECHO | 20.00% | 100.00% | 80.00% |

> Theoretical, not based on assets held over any period: an optimizer's target, estimated ex ante from the stated history and methods (PORT-GIPS-J04, I11). Supplemental information, never linked to a track record.
> Objective: mean-variance, expected return less delta / 2 x variance, delta 4.
> Covariance: ledoit_wolf (the default), shrinkage 0.09683943848678512608017591960244010, from 11 monthly total returns, 2025-02-28 to 2025-12-31, in Example model portfolio, custom weights: monthly total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close; annualized x12.
> Expected returns: historical, from Example model portfolio, custom weights: monthly total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close; annualized.
> Expected return, ex ante: 16.99% for the book, 26.39% at the target.
> Volatility, ex ante and annualized: 2.73% for the book, 4.16% at the target.
> Constraints: budget (default), box (default). Active at the target: budget, box.
> Turnover, one-way and cash included: 80.00%. Securities bought 80.00%, sold 80.00%; rotation 80.00%.
> Solver: CLARABEL 0.11.1 through cvxpy 1.9.4, optimal in 6 iterations; primal residual 1.5E-10, dual residual 2.6E-10, duality gap 2.4E-8; worst constraint violation 6.3E-11 (tolerance 1.0E-7).
> Covariance of the 4 assets with variance: rank 4, condition number 36.
