# Example analysis

Assam, Kerala and Rajasthan, Wed 16 Dec to Tue 22 Dec 2026. Energy is in million units (MU, the same as GWh).

This file is written by `uv run analysis.py`. Edit the script, not this file.

## Main findings

- **Rajasthan has most of the shortfall in energy terms:** 31.01 of 34.42 MU (90%).
- **As a share of what each state needed, Assam and Rajasthan are practically level:** 1.29% and 1.28%. Looking only at MU would hide this, because the states differ in size.
- **In Assam and Kerala, the worst day was also the day with the highest requirement.**
- **In Rajasthan, it was not:** the shortfall peaked on Sat 19 Dec, while the requirement peaked on Tue 22 Dec. On Sat 19 Dec the requirement rose by 2.21 MU from the day before, while supply fell by 0.34 MU.
- **Assam's figures are less certain,** because no second source covers it.

## Which state fell shortest?

| State | Days with data | Required | Supplied | Shortfall | Shortfall % | Days with a shortfall |
| --- | --- | --- | --- | --- | --- | --- |
| Rajasthan | 7 | 2423.60 | 2392.59 | 31.01 | 1.28 | 7 |
| Assam | 7 | 208.82 | 206.12 | 2.70 | 1.29 | 6 |
| Kerala | 7 | 625.67 | 624.96 | 0.71 | 0.11 | 1 |

The percentage is total shortfall ÷ total required, not an average of the daily percentages.

## How did the shortfall change from day to day?

Shortfall as a percentage of what was required:

| Day | Assam | Kerala | Rajasthan |
| --- | --- | --- | --- |
| Wed 16 Dec | 1.95 | 0.74 | 1.27 |
| Thu 17 Dec | 1.25 | 0.00 | 0.74 |
| Fri 18 Dec | 2.60 | 0.00 | 1.49 |
| Sat 19 Dec | 0.77 | 0.00 | 2.21 |
| Sun 20 Dec | 0.00 | 0.00 | 0.71 |
| Mon 21 Dec | 1.06 | 0.00 | 1.06 |
| Tue 22 Dec | 1.28 | 0.00 | 1.45 |

## Was the worst day the day with the highest requirement?

| State | Worst day | Shortfall | % | Required that day | Highest requirement | On |
| --- | --- | --- | --- | --- | --- | --- |
| Rajasthan | Sat 19 Dec | 7.70 | 2.21 | 348.84 | 355.93 | Tue 22 Dec |
| Assam | Fri 18 Dec | 0.80 | 2.60 | 30.81 | 30.81 | Fri 18 Dec |
| Kerala | Wed 16 Dec | 0.71 | 0.74 | 96.23 | 96.23 | Wed 16 Dec |

What changed on the worst day, compared with the day before (where that day is included):

| State | Day | Required | Supplied | Shortfall |
| --- | --- | --- | --- | --- |
| Rajasthan | Sat 19 Dec | +2.21 | -0.34 | +2.55 |
| Assam | Fri 18 Dec | +1.28 | +0.85 | +0.43 |

## How far can the figures be trusted?

| State | Sources agree | Sources disagree | One source only | No data | Largest supplied difference | Largest shortfall difference | Days with a warning |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Assam | 0 | 0 | 7 | 0 | - | - | 0 |
| Kerala | 7 | 0 | 0 | 0 | 0.03 | 0.00 | 0 |
| Rajasthan | 7 | 0 | 0 | 0 | 0.00 | 0.00 | 1 |

The middle columns count days; the differences are in MU. Agreement shows that two reports are consistent. It does not prove the figure, because both rely on data from the states and utilities.

## What this cannot tell you

- **Why** a shortfall happened. The table has no cause, such as an outage or a lack of supply.
- **Whether anyone lost power.** Zero means no shortfall was reported.
- **What usually happens.** One week is too short to show a trend, a season or a weekend effect.
- **An exact ranking of states.** States may estimate shortage in different ways, so small differences between them mean little.
