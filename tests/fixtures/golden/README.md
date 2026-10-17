# Golden cross-check fixture (Task 3.10)

Fully synthetic data: tickers end in `.DEMO`, source label `synthetic-golden`. No real market data.

## Files

- `golden_prices.csv`: 61 consecutive XNYS sessions, 2024-01-02 to 2024-03-28. Columns `<t>_close` (raw) and `<t>_adj_close` for `a` (GLDA.DEMO), `b` (GLDB.DEMO) and `x` (GLDX.DEMO, the benchmark).
- `golden_expected.json`: the values the engine must match at `rel=1e-8`.

## How the prices were made

`adj_close` starts at 100.0 and compounds a repeating 4-day return cycle 15 times (60 returns). Raw close is constant (A 50, B 25, X 100). Prices are stored at full float precision.

| Cycle day | A | B | X |
|---|---|---|---|
| 1 | +2% | +3% | +1% |
| 2 | -2% | -1% | -1% |
| 3 | +1% | -3% | -1% |
| 4 | -1% | +1% | +1% |

Holdings: 40 GLDA.DEMO, 120 GLDB.DEMO. Weights come from raw close on 2024-03-28: 2000 / 3000 of 5000, so 0.4 and 0.6.

## Reproducing the numbers in a spreadsheet

Open `golden_prices.csv` (rows 2..62 are the 61 sessions; use adj_close columns C, E, G and raw close columns B, D, F).

1. Returns (rows 3..62): `=C3/C2-1` for A, the same for B (E) and X (G). Portfolio: `=0.4*rA + 0.6*rB`.
2. Covariance (sample): `=COVARIANCE.S(rA, rB)`, `=VAR.S(rA)`, `=VAR.S(rB)`.
3. Portfolio volatility: `=SQRT(0.16*VAR.S(rA)+0.36*VAR.S(rB)+2*0.4*0.6*COVARIANCE.S(rA,rB))*SQRT(252)`, or `=STDEV.S(rP)*SQRT(252)`.
4. Risk contributions: `RC_A = 0.4*(0.4*VAR.S(rA)+0.6*COVARIANCE.S(rA,rB)) / VAR.S(rP)`, and likewise for B. They sum to 1.
5. Correlation: `=CORREL(rA, rB)`. Benchmark beta: `=SLOPE(rP, rX)`; correlation `=CORREL(rP, rX)`; volatility `=STDEV.S(rX)*SQRT(252)`.
6. Growth: V0 = 1, `V_t = V_(t-1)*(1+rP_t)`. Total return `=V60-1`.
7. Annualized return: `=V60^(365.25/86)-1`, where 86 = days from 2024-01-02 to 2024-03-28.
8. Max drawdown: running peak `=MAX(V0:V_t)`, drawdown `=V_t/peak-1`, then `=MIN(drawdowns)`.
9. Concentration: largest 0.6, top-3 0.4+0.6 = 1.0, HHI `=0.4^2+0.6^2` = 0.52, effective positions `=1/HHI`.
10. Benchmark growth and drawdown: repeat 6-8 with rX.

Every cycle sums to zero, so all sample means are 0 and each figure also has a closed form (see the Task 3.10 stage-1 review).

## Hand derivations of the expected values (E1-E13)

"e-4" means a cycle sum in squared decimal returns (2% x 3% = 6e-4). Fifteen cycles, n - 1 = 59.

**E1. Valuation (raw close, 2024-03-28).** A: 40 x 50 = 2000. B: 120 x 25 = 3000. Total 5000. wA = 0.4, wB = 0.6. (With adjusted close the weights would be 0.2514 / 0.7486, so this separates raw from adjusted.)

**E2. Portfolio return cycle, r = 0.4A + 0.6B.** Day 1: 0.4*2 + 0.6*3 = 2.6%. Day 2: -0.8 - 0.6 = -1.4%. Day 3: 0.4 - 1.8 = -1.4%. Day 4: -0.4 + 0.6 = +0.2%. Sum 0.

**E3. Covariance (ddof 1, daily).** Per cycle: sum A^2 = 4+4+1+1 = 10e-4; sum B^2 = 9+1+9+1 = 20e-4; sum AB = 6+2-3-1 = 4e-4. varA = 150e-4/59 = 2.542372881e-4. varB = 300e-4/59 = 5.084745763e-4. covAB = 60e-4/59 = 1.016949153e-4.

**E4. Portfolio volatility.** w'Sw = (2.6^2 + 1.4^2 + 1.4^2 + 0.2^2) = 10.72e-4 per cycle, so 160.8e-4/59 = 2.725423729e-4. Same as 0.16 varA + 0.36 varB + 0.48 covAB. Annualized = sqrt(2.725423729e-4 x 252) = sqrt(0.06868068) = 0.2620699868.

**E5. Risk contributions (cycle units).** (Sw)_A = 0.4*10 + 0.6*4 = 6.4. (Sw)_B = 0.4*4 + 0.6*20 = 13.6. w'Sw = 10.72. RC_A = 0.4*6.4/10.72 = 16/67 = 0.2388059701. RC_B = 0.6*13.6/10.72 = 51/67 = 0.7611940299. Sum 1.

**E6. Correlation.** corr(A,B) = 4/sqrt(10*20) = 0.2828427125. Diagonal 1.

**E7. Growth path.** f = 1.026 x 0.986 x 0.986 x 1.002 = 0.999468042192. V0 = 1; V1 = 1.026; V2 = 1.011636; V3 = 0.997473096; V4 = 0.999468042192. V60 = f^15 = 0.992050277303. V59 = V3 x f^14 = 0.990070137029.

**E8. Total return.** 0.992050277303 - 1 = -0.007949722697.

**E9. Annualized return.** Calendar days 2024-01-02 to 2024-03-28 = 86. Exponent 365.25/86 = 4.2470930233. 0.992050277303^4.2470930233 - 1 = -0.033330027074.

**E10. Max drawdown.** Running peak is V1 = 1.026 (later cycle peaks are lower because f < 1). The trough is day 3 of the last cycle (t = 59), not the final point. 0.990070137029/1.026 - 1 = -0.035019359621.

**E11. Concentration.** Largest 0.6. Top-3 = 0.4 + 0.6 = 1.0 (two positions). HHI = 0.16 + 0.36 = 0.52. Effective positions = 1/0.52 = 1.923076923.

**E12. Benchmark X.** Sum X^2 per cycle = 4e-4, so varX = 60e-4/59 and volatility = sqrt(1.016949153e-4 x 252) = 0.1600847233. Cov(portfolio, X) per cycle = 2.6*1 + 1.4 + 1.4 + 0.2 = 5.6e-4, so beta = 5.6/4 = 1.4 and correlation = 5.6/sqrt(10.72*4) = 0.8551861105. Growth factor g = 1.01 x 0.99 x 0.99 x 1.01 = 0.99980001; V60 = g^15 = 0.997004345943, total -0.002995654057, annualized -0.012661081655. Max drawdown: peak 1.01 at t = 1, trough on day 3 of the last cycle; 0.9801 x g^14 - 1 = -0.022640578431.

**E13. Windows and warnings.** Valuation session 2024-03-28. Risk window 2024-01-03 to 2024-03-28, 60 observations (the minimum). Performance window 2024-01-02 to 2024-03-28, 61 sessions (one above the 60-session minimum). Coverage: 60 candidate, 60 valid, 0 missing per ticker. The 1-year request starts before any price, so the only warnings are two WINDOW_SHORTENED.

## Edge cases covered and not covered

Covered: shortened window from a late start (G3, G4); the exact minimum of 60 risk returns and a 61-session performance window, one above the 60-session minimum (G3); trough before the end (G11); top-3 with fewer than 3 positions (G12); raw versus adjusted close (G2, G9). Not covered here (regular data cannot exercise them; see Tasks 3.2, 3.5, 3.7): zero portfolio variance, zero-variance holding, negative risk contribution, zero-variance benchmark, internal gaps, 2% quality warning, valuation fallback.
