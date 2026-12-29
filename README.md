# TFSA Contribution Room Tracker

Works out how much room someone has left in their Canadian Tax-Free Savings Account (TFSA), and flags over-contributions.

The arithmetic looks simple, but the details matter: withdrawals only give room back the following January, moving money between accounts can use room by accident, and going over the limit is generally taxed at 1% per month. When the data is unclear, this project prefers to **understate room rather than overstate it**.

![The main page: $27,500.00 of room left, and two imported transactions waiting for an answer](docs/room-and-questions.jpg)

*The screenshots use made-up data.*

## Status

| Part | State |
|---|---|
| Room calculation | Done, with tests |
| PostgreSQL tables and storage code | Done, with tests |
| Wealthsimple CSV import with duplicate detection and undo | Done, with tests |
| FastAPI web API | Done, with tests |
| Web page for everyday use | Done, checked by hand in a browser |

## What the calculation handles

- Annual limits from 2009 to 2027, based on age and Canadian residency
- Starting from a CRA figure or from the full transaction history, and showing any difference between them
- Over-contributions, with the date each one started and ended
- Transactions near year-end that could count in either year
- Direct transfers between TFSAs
- Contributions made while not resident in Canada
- Clear labels when a result is provisional, unverified or incomplete

## What the import handles

- Files that overlap: each transaction is added once, but two identical deposits on the same day are both kept
- Near matches, such as a transaction that was also typed in by hand: the user is asked
- Row types it does not recognize: it asks instead of guessing, and never adds room in the meantime
- Undoing an import without losing transactions that another file also contains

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

Without the database set up, the storage tests are skipped.

## Setting up the database

You need PostgreSQL running on your computer (developed on version 18). On Windows:

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python scripts/setup_database.py
```

The script asks for your PostgreSQL administrator password, uses it once and does not save it. It creates two databases, `tfsa` and `tfsa_test`, and a separate login with a random password, saved in `.env`. Git ignores that file.

After that, `python -m unittest` also runs the storage and API tests. They erase and rebuild `tfsa_test` each time, and never touch `tfsa`.

## Running the app

After setting up the database:

```
python -m tfsa
```

Then open http://127.0.0.1:8000. The page asks for your birth date and TFSA first, and after that you can import a file. It works without an internet connection.

![The list of transactions, with buttons to edit and delete](docs/transactions.jpg)

To see every API action, open http://127.0.0.1:8000/docs. That page needs the internet to load.

The app has no sign-in, so it is only for your own computer. It does not accept connections from other devices, and it refuses requests that come from other websites.

## Project layout

| Path | Contents |
|---|---|
| `tfsa/limits.py` | Annual TFSA limits |
| `tfsa/models.py` | Inputs, results and validation |
| `tfsa/room.py` | The room calculation |
| `tfsa/storage/tables.py` | Database tables |
| `tfsa/storage/repository.py` | Saves data and loads it for the calculation |
| `tfsa/wealthsimple.py` | Reads Wealthsimple's activities export |
| `tfsa/storage/importer.py` | Imports files, finds duplicates and undoes imports |
| `tfsa/api/` | The web API, and the checks that keep other websites out |
| `tfsa/web/` | The page itself: plain HTML, CSS and JavaScript |
| `migrations/` | Versioned changes to the tables |
| `scripts/setup_database.py` | Creates the local databases |
| `tests/` | Tests for the rules, tables and storage code |
| `DECISIONS.md` | The rules, edge cases and database design |

## Disclaimer

This is a personal project, not tax advice. Check your room with the Canada Revenue Agency before contributing.
