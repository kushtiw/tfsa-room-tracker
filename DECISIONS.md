# TFSA Contribution Room Tracker: Decisions

Stack: Python, FastAPI, PostgreSQL. Last updated: 2026-12-29. The room calculation comes first, before the database and CSV import.

**Guiding rule:** when the data is unclear, prefer understating room to overstating it. Overstated room can lead to a taxed over-contribution.

Sections 1 to 5 are agreed. Section 6 lists what is still open.

## 1. TFSA rules

### 1.1 Annual room

- Room at January 1 = unused room from the previous year (can be negative) + the previous year's withdrawals + the new year's limit.
- A year's limit counts if the user is at least 18 at some point in the year and resident in Canada at any time during it. It is never prorated.

| Years | Limit per year |
|---|---|
| 2009-2012 | $5,000 |
| 2013-2014 | $5,500 |
| 2015 | $10,000 |
| 2016-2018 | $5,500 |
| 2019-2022 | $6,000 |
| 2023 | $6,500 |
| 2024-2026 | $7,000 |
| 2027 | $7,500 |

Useful test values: the limits total $109,000 for 2009-2026 and $116,500 for 2009-2027.

### 1.2 Starting room: support both sources

- Use a CRA January 1 figure if there is one. Otherwise calculate room from the full history.
- If both are available, show any difference. Never silently pick one.
- Store the January 1 the figure applies to and the date it was looked up. Keep every lookup and use the latest.
- Transactions before that January 1 never change the CRA-based room.
- A figure looked up before March 1 of its year is **provisional**, because issuers have until the end of February to report the previous year. Ask the user to check again later.
- While it is provisional, also show a **cautious estimate**: the CRA figure minus the previous year's imported contributions, without adding back that year's withdrawals.
- Keep comparing the two figures after the provisional label is gone, because issuers can file late or incorrectly.

### 1.3 Incomplete history

- The user confirms each eligible year as complete, including years with no activity.
- With no CRA figure, the result reads "unverified: actual room may be lower" until every year is confirmed.
- A late change to a confirmed year **warns but does not reset** the confirmation.
- The warning stays beside the room figure until dismissed, and the confirmation date is stored.
- Contributions with no statement can be entered by hand and are marked as user-reported.

### 1.4 Residency

- Store residency as date ranges with a start and an optional end. Reject overlaps.
- Flag contributions made on a day outside every range. **Warn only, with no tax estimate.**
- Offer a shortcut question: "Have you lived in Canada continuously since you turned 18?"

### 1.5 Transfers

- A direct transfer between TFSAs does not affect room. Withdrawing and redepositing the money yourself does.
- CSV labels are not trusted. "TRANSFER IN" may be money from a chequing account, which is a contribution.
- The app suggests pairs and the user confirms them. One side can be confirmed alone if the other account is not imported.
- Until confirmed, a transfer in uses room and a transfer out adds none.
- Amounts do not have to match exactly, because of transfer fees. The fee is not a withdrawal.

### 1.6 Which year a transaction counts in

- Store both the transaction date and the posting date. Use the transaction date when there is one.
- **Two dates in different years:** ask. Until confirmed, count withdrawals in the later year and contributions in the earlier year.
- **Only one date (such as Wealthsimple deposits):** ask about any contribution or withdrawal dated December 27 to January 5. Until confirmed:
  - Contributions stay in the year of the file's date, except when starting from a CRA figure (see below). Moving a January 2 contribution back to December would falsely show an excess for people who waited for new room.
  - Withdrawals dated December 27 to 31 count in the next year, so their room is not added back too early.
  - The note says what would change if the date is wrong, because a contribution that really arrived in December could hide an excess.
- **Starting from a CRA figure:** if an unconfirmed transaction could fall on either side of that January 1, money in counts after the figure and uses room, and money out is left out, because the figure may already include it. This covers two dates on either side of January 1, and single dates from December 27 to 31. The full-history calculation is not affected.
- Store the confirmed year on the transaction. Never change the original dates.

### 1.7 Over-contributions

- Show available room and excess separately. Available room stops at $0.
- Show the excess amount, the date it began and a warning that CRA generally charges 1% per month. **No tax estimate.**
- Keep past excess periods in the history, even after the excess is gone.
- Process transactions in date order. Yearly totals give wrong answers.
- A withdrawal reduces an existing excess. Any part beyond the excess only adds room on the next January 1. Do not count the same dollars twice.
- When a withdrawal and contribution fall on the same day in an unknown order, process the withdrawal first.

### 1.8 Unusual cases

- **Investments moved in from a non-registered account:** a contribution equal to their market value that day. Ask the user for the Canadian dollar value.
- **Foreign currency deposits:** ask the user for the Canadian dollar value. Never add up raw foreign amounts.
- If a value is missing, label the whole result **"incomplete"** until it is entered.
- **Transfers after a relationship breakdown or a spouse's death:** the user can mark a transaction "doesn't affect room" and must give a reason. The app does not check the legal conditions.
- Keep every transaction marked "doesn't affect room" visible in a list, because a mistake there overstates room.

## 2. Storing imports

- Keep raw rows and transactions separate. Raw rows are never changed.
- Store every raw row, including skipped duplicates, and link it to its transaction. Several rows can link to one transaction.
- Manual entries have no linked raw row unless the user confirms that an imported row is the same transaction.
- User-deleted transactions are marked as deleted, not removed, so a later import does not bring them back.
- There is no edit history.
- Support several users, each with one or more TFSA accounts. Each import belongs to one account.

### Row types

- Known types that do not affect room (trades, dividends, withheld tax) are stored as raw rows only.
- For an unrecognized type, import the rest of the file and ask about that row. Until answered, money in uses room and money out adds none.
- An answer applies to that row only, not to every row with the same label.

### Account ID

- Store the CSV's account ID with the TFSA account on first import. Use it to catch files uploaded to the wrong account and to split combined exports.
- Show only the last four characters and keep it out of logs.

### Undoing an import

- Remove a transaction only if no other active import has a row linked to it.
- Ask first about any affected transaction the user edited or confirmed as a transfer.
- Never delete manual entries. If one was linked to an imported row, undo restores its original values, unless another active import still supports it.

## 3. Detecting duplicate CSV rows

1. Compare only within the same account, and always against raw rows, not edited values.
2. If the bank provides a reliable unique ID, match on that.
3. Otherwise, build a fingerprint from the date, time, type, amount, currency, symbol and description, ignoring capitals and extra spaces. A row that differs only by its time is a near match, not a duplicate.
4. Count rows with that fingerprint in the new file. Compare with the number of existing transactions linked to raw rows with that fingerprint, including user-deleted ones. Add only the difference.
5. Ask about near matches: same direction, currency and amount, but a different date, time or description.
   - Rows in the same file are never compared with each other, because one file lists each transaction once.
   - Two imported rows: up to 3 days apart, so weekly deposits do not trigger it.
   - An imported row and a manual entry: up to 30 days apart. If several manual entries could match, list them all.
   - Until answered, count both contributions but only one withdrawal. The new withdrawal is stored as unknown money out, which adds no room.
   - If an imported row and a manual entry are the same, link them and use the file's values. Keep the manual entry's original values so undo can restore them.
6. List skipped rows after each import and let the user add one back.

| Already stored | In new file | Added |
|---|---|---|
| 0 | 2 | 2 |
| 1 | 2 | 1 |
| 2 | 2 | 0 |
| 2 | 1 | 0 |

**Known limit:** two real, identical contributions split across two files look like one. The skipped-row list is the safeguard.

## 4. Tables

Store money as `NUMERIC(12,2)`, never floating point. The exact definitions are in `tfsa/storage/tables.py`.

| Table | Purpose | Main columns |
|---|---|---|
| `users` | People using the app | `id`, `date_of_birth` |
| `residency_periods` | Residency date ranges | `user_id`, `start_date`, `end_date` (optional) |
| `annual_limits` | TFSA limit per year | `year`, `amount` |
| `accounts` | TFSA accounts | `id`, `user_id`, `institution`, `nickname`, `external_id` (the CSV's account ID) |
| `cra_room_figures` | Every CRA lookup | `user_id`, `as_of_year`, `amount` (can be negative), `looked_up_on` |
| `year_confirmations` | Years marked complete | `user_id`, `year`, `confirmed_at` |
| `warnings` | Warnings that stay until dismissed | `user_id`, `year`, `kind`, `created_at`, `dismissed_at` |
| `imports` | Uploaded files | `id`, `account_id`, `filename`, `uploaded_at`, `undone_at` |
| `import_rows` | Unchanged CSV rows | `id`, `import_id`, `row_number`, `raw_data`, `bank_transaction_id`, `fingerprint`, `status`, `transaction_id` |
| `transactions` | Version used in calculations | `id`, `account_id`, `kind`, `amount` (CAD, empty until known), `original_amount`, `currency`, `no_room_effect_reason`, `transaction_date`, `posting_date`, `confirmed_year`, `source`, `manual_original` (values before linking), `user_edited`, `deleted_at` |
| `transfer_confirmations` | Confirmed direct transfers | `id`, `out_transaction_id`, `in_transaction_id` (at least one required) |

Room and excess are calculated from these tables, not stored.

- PostgreSQL itself refuses overlapping residency periods, negative amounts, missing dates and blank reasons, so a bug in the app cannot save them.
- When data comes from the database, the limits come from `annual_limits`. A new year needs only a new row.

## 5. Where it runs

- The first version runs only on the owner's computer, with one person using it and no sign-in.
- The server accepts connections only from that computer (`127.0.0.1`).
- Keep `user_id` in the tables from the start, so an established sign-in service can be added later without restructuring them.
- Do not put it online or on a shared network until sign-in is added.
- Each request is saved completely or not at all, and the reply is sent only after saving succeeds.
- The API shows only the last four characters of an account ID, or a few more if two accounts share the same ending.
- The page contains no rules about room. It shows what the API returns and sends back the user's answers.
- The browser may load and contact only the app itself. The developer page at `/docs` is the one exception, and it loads a fixed, verified version of its display code.
- Reject requests that come from other websites. Without sign-in, a page open in the same browser could otherwise try to reach the app.

## 6. Still open

- **CSV format:** Wealthsimple's activities export is first (decided). Seen in one sample of 11 rows:
  - Columns: `effective_date`, `effective_time`, `settlement_date`, `account_id`, `account_name`, `account_type`, `activity_type`, `activity_sub_type`, `description`, `direction`, `symbol`, `name`, `currency`, `quantity`, `unit_price`, `commission`, `net_cash_amount`.
  - There is no unique transaction ID, so duplicates need the count comparison.
  - A deposit appears as `MoneyMovement` / `EFT` / "Deposit" with a positive `net_cash_amount`.
  - `settlement_date` is filled in for trades but blank for the deposit, so the two-date year-end check cannot work on it.
  - `Tax` / `NRT` rows are tax withheld on dividends. They say nothing about the user's residency and must not trigger the non-resident warning.
  - Three exports made on the same day had identical rows, including times and descriptions. Exports made weeks apart have not been compared.
  - Not seen yet: withdrawals, transfers, interest and other deposit types. The import asks about these.

## Sources

The limits and main tax rules were checked through web search summaries on 2026-12-29. Read the CRA pages in full before relying on the calculations.

- [CRA: Before you contribute to a TFSA](https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/tax-free-savings-account/contributing/before.html)
- [CRA: TFSA and other registered plan limits](https://www.canada.ca/en/revenue-agency/services/tax/registered-plans-administrators/pspa/mp-rrsp-dpsp-tfsa-limits-ympe.html)
- [CRA: Tax on excess TFSA amounts](https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/tax-free-savings-account/owing-tax/excess.html)
- [CRA: Tax on non-resident TFSA contributions](https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/tax-free-savings-account/owing-tax/non-resident.html)
- [CRA: How to contribute to a TFSA](https://www.canada.ca/en/revenue-agency/services/tax/individuals/topics/tax-free-savings-account/contributing/how.html)
