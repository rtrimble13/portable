### VaR backtest: Risky test history, custom weights, to 2025-12-31 (theoretical, daily, hypothetical P&L)

| Confidence | Periods | Expected | Exceptions | Kupiec LR | Kupiec p | Independence LR | Independence p | Conditional LR | Conditional p |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 95.00% | 500 | 25.00 | 23 | 0.17 | 0.6776 | 2.72 | 0.0989 | 2.90 | 0.2350 |
| 97.50% | 500 | 12.50 | 13 | 0.02 | 0.8868 | 0.70 | 0.4043 | 0.72 | 0.6991 |

> Theoretical, ex ante: the book as it stands on its date, measured over its securities' own history, not over any period it was held (PORT-GIPS-I11). Supplemental information, never linked to a track record (PORT-GIPS-J04), and not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01).
> Tested: 500 sessions, 2024-02-01 to 2025-12-31. Each against the historical VaR of the book held at the end of the session before it (the membership in force that day), estimated from the 250 sessions before it, in Risky test history, custom weights: daily total returns from its stored unadjusted closes, splits and dividends, each dividend reinvested at its ex-date close.
> Realized: the hypothetical P&L, the book held through the period with no trade, fee or flow. An exception is a loss greater than the VaR.
> 1 distinct set(s) of weights held over the span.
> Kupiec: the exception rate against 1 - a, chi-squared with one degree of freedom. Independence (Christoffersen): whether an exception makes the next more likely, with one. Conditional coverage: the two summed, with two.
> Each p-value is set beside a significance of 0.05 (the default): below it, the test rejects. Not rejecting is not acceptance.
> Each confidence expects at least 5 exceptions, or it is refused.

### Exceptions: periods whose loss exceeded the VaR forecast for them

| Period | Confidence | Loss | VaR |
|:---|---:|---:|---:|
| 2024-02-23 | 95.00% | 1.30% | 1.20% |
| 2024-04-29 | 95.00% | 1.48% | 1.08% |
| 2024-05-21 | 95.00% | 1.37% | 99.3 bps |
| 2024-05-22 | 95.00% | 1.53% | 1.08% |
| 2024-06-14 | 95.00% | 1.18% | 1.08% |
| 2024-09-11 | 95.00% | 1.51% | 99.3 bps |
| 2024-09-17 | 95.00% | 1.67% | 99.3 bps |
| 2024-09-18 | 95.00% | 1.38% | 1.08% |
| 2024-10-28 | 95.00% | 1.28% | 1.14% |
| 2024-11-07 | 95.00% | 1.35% | 1.14% |
| 2024-11-14 | 95.00% | 1.36% | 1.14% |
| 2024-11-15 | 95.00% | 1.42% | 1.14% |
| 2024-12-06 | 95.00% | 1.36% | 1.18% |
| 2024-12-10 | 95.00% | 1.94% | 1.28% |
| 2025-02-06 | 95.00% | 1.40% | 1.28% |
| 2025-03-14 | 95.00% | 2.54% | 1.28% |
| 2025-06-18 | 95.00% | 1.49% | 1.23% |
| 2025-07-14 | 95.00% | 1.52% | 1.28% |
| 2025-09-12 | 95.00% | 1.62% | 1.23% |
| 2025-10-17 | 95.00% | 1.30% | 1.23% |
| 2025-11-03 | 95.00% | 1.39% | 1.15% |
| 2025-11-20 | 95.00% | 1.94% | 1.21% |
| 2025-11-28 | 95.00% | 1.24% | 1.15% |
| 2024-04-29 | 97.50% | 1.48% | 1.38% |
| 2024-05-22 | 97.50% | 1.53% | 1.38% |
| 2024-09-11 | 97.50% | 1.51% | 1.37% |
| 2024-09-17 | 97.50% | 1.67% | 1.38% |
| 2024-11-15 | 97.50% | 1.42% | 1.37% |
| 2024-12-10 | 97.50% | 1.94% | 1.38% |
| 2025-02-06 | 97.50% | 1.40% | 1.38% |
| 2025-03-14 | 97.50% | 2.54% | 1.40% |
| 2025-06-18 | 97.50% | 1.49% | 1.38% |
| 2025-07-14 | 97.50% | 1.52% | 1.40% |
| 2025-09-12 | 97.50% | 1.62% | 1.36% |
| 2025-11-03 | 97.50% | 1.39% | 1.36% |
| 2025-11-20 | 97.50% | 1.94% | 1.39% |
