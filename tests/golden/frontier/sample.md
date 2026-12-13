### Efficient frontier for the book's assets: Example model portfolio, custom weights, 2025-12-31 (theoretical, ex ante)

| Point | Expected return | Volatility | ALFA | BRAV | CHAR | ECHO |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 18.99% | 1.31% | 0.0 bps | 100.00% | 0.0 bps | 0.0 bps |
| 2 | 19.37% | 1.38% | 0.0 bps | 94.74% | 0.00% | 5.26% |
| 3 | 19.76% | 1.48% | 0.0 bps | 89.47% | 0.00% | 10.53% |
| 4 | 20.15% | 1.59% | 0.0 bps | 84.21% | 0.00% | 15.79% |
| 5 | 20.54% | 1.72% | 0.0 bps | 78.95% | 0.00% | 21.05% |
| 6 | 20.93% | 1.85% | 0.0 bps | 73.68% | 0.00% | 26.32% |
| 7 | 21.32% | 1.99% | 0.0 bps | 68.42% | 0.00% | 31.58% |
| 8 | 21.71% | 2.14% | 0.0 bps | 63.16% | 0.00% | 36.84% |
| 9 | 22.10% | 2.30% | 0.0 bps | 57.89% | 0.0 bps | 42.11% |
| 10 | 22.49% | 2.46% | 0.0 bps | 52.63% | 0.0 bps | 47.37% |
| 11 | 22.88% | 2.62% | 0.0 bps | 47.37% | 0.0 bps | 52.63% |
| 12 | 23.27% | 2.78% | 0.0 bps | 42.11% | 0.0 bps | 57.89% |
| 13 | 23.66% | 2.95% | 0.0 bps | 36.84% | 0.00% | 63.16% |
| 14 | 24.05% | 3.12% | 0.0 bps | 31.58% | 0.00% | 68.42% |
| 15 | 24.44% | 3.29% | 0.0 bps | 26.32% | 0.00% | 73.68% |
| 16 | 24.83% | 3.46% | 0.0 bps | 21.05% | 0.00% | 78.95% |
| 17 | 25.22% | 3.63% | 0.0 bps | 15.79% | 0.0 bps | 84.21% |
| 18 | 25.61% | 3.81% | 0.0 bps | 10.53% | 0.00% | 89.47% |
| 19 | 26.00% | 3.98% | 0.0 bps | 5.26% | 0.00% | 94.74% |
| 20 | 26.39% | 4.16% | 0.0 bps | 0.0 bps | 0.00% | 100.00% |

> Theoretical, not based on assets held over any period: an optimizer's target, estimated ex ante from the stated history and methods (PORT-GIPS-J04, I11). Supplemental information, never linked to a track record.
> Frontier: 20 points evenly spaced in expected return, from the constrained minimum-variance portfolio (18.99%) to the constrained maximum-return one (26.39%). Each is the least variance for at least its expected return, under the same constraints.
> Covariance: ledoit_wolf (the default), shrinkage 0.09683943848678512608017591960244010, from 11 monthly total returns, 2025-02-28 to 2025-12-31, in Example model portfolio, custom weights: monthly total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close; annualized x12.
> Expected returns: historical, from Example model portfolio, custom weights: monthly total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close; annualized.
> The book, ex ante: expected return 16.99%, volatility 2.73%.
> Constraints: budget (default), box (default). Active at one point or more: box, budget.
> Solver: CLARABEL 0.11.1 through cvxpy 1.9.4; every point optimal, in 7 to 11 iterations; largest primal residual 1.8E-10, dual residual 5.9E-11, duality gap 8.6E-9; worst constraint violation 1.6E-11 (tolerance 1.0E-7). The maximum return was found optimal in 6 iterations.
> Covariance of the 4 assets with variance: rank 4, condition number 36.
