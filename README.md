# TFSA Contribution Room Tracker

Works out how much room someone has left in their Canadian Tax-Free Savings Account (TFSA), and flags over-contributions.

The arithmetic looks simple, but the details matter: withdrawals only give room back the following January, moving money between accounts can use room by accident, and going over the limit is generally taxed at 1% per month. When the data is unclear, this project prefers to **understate room rather than overstate it**.

## Status

| Part | State |
|---|---|
| Room calculation | Done, with tests |
| PostgreSQL storage | Planned |
| Wealthsimple CSV import with duplicate detection | Designed |
| FastAPI web API | Planned |

## What the calculation handles

- Annual limits from 2009 to 2027, based on age and Canadian residency
- Starting from a CRA figure or from the full transaction history, and showing any difference between them
- Over-contributions, with the date each one started and ended
- Transactions near year-end that could count in either year
- Direct transfers between TFSAs
- Contributions made while not resident in Canada
- Clear labels when a result is provisional, unverified or incomplete

## Example

Someone has used all their room, withdraws $3,000 in March and puts it back in June. The net change is zero, but it is still an over-contribution:

```python
from datetime import date
from decimal import Decimal

from tfsa.models import Kind, Profile, ResidencyPeriod, Transaction
from tfsa.room import calculate_room

# Turns 18 in 2026, so 2026's $7,000 is their only room.
profile = Profile(date(2008, 5, 1), (ResidencyPeriod(date(2008, 5, 1)),))

transactions = [
    Transaction("1", Kind.CONTRIBUTION, Decimal(7000), date(2026, 1, 10)),
    Transaction("2", Kind.WITHDRAWAL, Decimal(3000), date(2026, 3, 1)),
    Transaction("3", Kind.CONTRIBUTION, Decimal(3000), date(2026, 6, 1)),
]

report = calculate_room(profile, transactions, as_of=date(2026, 7, 1))
print(report.headline.available_room)  # 0
print(report.headline.excess)          # 3000
print(report.headline.excess_since)    # 2026-06-01
```

## Running the tests

The calculation needs only Python (developed on 3.13), with no packages to install:

```
python -m unittest
```

## Project layout

| Path | Contents |
|---|---|
| `tfsa/limits.py` | Annual TFSA limits |
| `tfsa/models.py` | Inputs, results and validation |
| `tfsa/room.py` | The room calculation |
| `tests/` | Tests for each rule |
| `DECISIONS.md` | The rules, edge cases and database design |

## Disclaimer

This is a personal project, not tax advice. Check your room with the Canada Revenue Agency before contributing.
