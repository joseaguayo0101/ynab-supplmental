---
name: ynab-reconcile
description: Reconcile a YNAB account against a bank activity CSV through the YNAB API. Finds uncleared matches, duplicates, amount mismatches, unmatched entries and missing transactions, then works through them set by set with the user's approval, letting the user choose whether the agent or the user makes each change. Use when the user wants to reconcile, clear, or compare YNAB transactions against a bank or credit card download.
---

# YNAB reconcile

Reconcile one YNAB account against one bank activity file, one set at a time, with the user approving every change.

Scripts (Python 3, standard library only), run from this skill's directory:
- `scripts/ynab.py` — API access: token check, snapshots, diffs, balances, checklists, apply, verify, reconcile.
- `scripts/match.py` — matches the bank CSV to a snapshot and sorts results into sets.
- `references/ynab-api.md` — API facts and pitfalls. Read it before changing anything not covered here.

Run `python3 scripts/ynab.py -h` and `python3 scripts/match.py -h` for all options.

## Rules

1. **No change without explicit approval** of the specific items. "Delete 1, 2, 3" means only those.
2. **Never print, echo, or ask the user to paste the token.** Ask where it is stored.
3. **Never do money math by hand.** Use script output for every number and total.
4. **Always work from full history.** The scripts handle this; never fetch transactions without `since_date`.
5. **Answer only what was asked.** Report only the current set. No extra sections, no advice the user did not request.
6. **Tables, short and direct.** No filler, no praise, no restating the request.
7. **A duplicate has the same sign, amount and date (±1 day).** A charge and a refund are never duplicates; they are an offsetting pair.
8. **Re-check before writing.** `apply` does this automatically and skips anything that changed.
9. **Report what YNAB actually saved,** including anything it set on its own (for example, a payee's default category).
10. **Admit mistakes in one line and move on.**
11. Keep snapshots and logs in `~/.cache/ynab-reconcile/` (created private). Never write the user's data into this skill directory.

## Step 0 — Gather inputs (ask only for what is missing)

Check saved defaults first: `python3 scripts/ynab.py config`.

| Input | How to get it |
|---|---|
| Token location | Ask: file path, macOS Keychain service name, or `YNAB_TOKEN` env var. If they have none: YNAB → Account Settings → Developer Settings → New Token, stored in Keychain (`security add-generic-password -a "$USER" -s ynab-api-token -w`) or a `chmod 600` file. |
| Plan | Ask, or run `ynab.py check` and let them pick from the list. |
| Account | Ask, or run `ynab.py accounts --plan <plan>` and let them pick. |
| Bank activity file | Ask for the path. If not given, list recent candidates and ask which one: `ls -lt ~/Downloads/*.csv ~/Downloads/*.CSV 2>/dev/null \| head`. Never assume. A YNAB export is not a bank file; `match.py` rejects it. |

Pass the token source with `--token-file PATH` or `--keychain NAME` (global options, before the command), or set `YNAB_TOKEN_FILE` / `YNAB_KEYCHAIN_SERVICE`.

Offer once to save non-secret defaults:
`python3 scripts/ynab.py config --set token_file=PATH plan=NAME account=NAME`

If the token file is readable by others, the script warns. Tell the user and offer `chmod 600`.

## Step 1 — Load and match

```bash
python3 scripts/ynab.py check
python3 scripts/ynab.py snapshot --plan P --account A          # prints the snapshot path (S0)
python3 scripts/match.py run --snapshot S0 --bank BANK.csv     # prints the buckets path and a summary
```

- Exit code 2 from `match.py` means it could not identify the columns. Show the user the headers and ask which column is the date, description, and amount (or debit and credit). Re-run with `--columns date=...,desc=...,amount=...`.
- Bank sign convention is detected automatically (`sign as-is` or `flip` in the summary).
- Show the user the summary table. Then start with the first set that has items.

## Step 2 — Work the sets

Order (do not reorder; each set shrinks the next):

| # | Set | Default action |
|---|---|---|
| 1 | `matched_uncleared` — on bank, uncleared in YNAB | clear |
| 2 | `duplicates` — bank has one, YNAB has two | delete the uncleared copy |
| 3 | `mismatches` — amount differs, or one charge split across entries | fix amount and clear / clear |
| 4 | `unmatched_uncleared` — uncleared, not on bank, inside the bank date range | none; user decides per item |
| 5 | `missing_from_ynab` — on bank, not in YNAB | add as cleared, existing payee |

Info only (show when relevant, no action): `pending` (newer than the bank file), `cleared_not_on_bank`.

### The loop, for every set

1. **Show**: `python3 scripts/match.py show --buckets B --set NAME`. Present the table as is, then the options.
2. **Agree**: wait for the user. Accept narrowing ("only 1, 3"), per-item choices, and corrections.
3. **Act** using the user's option (below).
4. **Verify** against fresh YNAB data (`apply` does it automatically; `verify` for user-made changes).
5. **Report**: the result table and before/after balances. Nothing else.
6. **Refresh**: take a new snapshot, run `ynab.py diff PREV NEW` to catch anything else that changed, and re-run `match.py run` before showing the next set. Item numbers can change after a refresh.
7. **Next**: move on only when the user agrees the set is done.

### Options to offer at the end of each set

```
Options:
  A) I do it      — <one line saying exactly what will change>
  B) You do it    — I give you a checklist; you edit in YNAB and reply "done"
  C) Pick items   — e.g. "A: 1,2  B: 3" or "skip 3"
  D) Skip this set
```

**A — agent does it**
```bash
python3 scripts/ynab.py apply --buckets B --set NAME --select 1,2,3            # dry run: show it
python3 scripts/ynab.py apply --buckets B --set NAME --select 1,2,3 --yes      # execute after approval
```
Per-item action override: `--choose 4=delete,5=clear`. Use `--force` only if the user approves after seeing why a precheck skipped an item.

**B — user does it**
```bash
python3 scripts/ynab.py checklist --buckets B --set NAME --select 1,2,3
# user edits in YNAB, replies "done"
python3 scripts/ynab.py verify --buckets B --set NAME --select 1,2,3
python3 scripts/ynab.py snapshot ...   &&   python3 scripts/ynab.py diff PREV NEW
```
Report: what was verified, what is not done, and any other changes the diff found (the user may fix things differently, e.g. change an amount instead of deleting).

**C — mixed**: run A for the agent's items first, verify, then give the checklist for the rest.

**D — skip**: note the set as deferred; list it in the final summary.

### Set-specific guidance

- **duplicates**: keep the cleared copy, delete the uncleared one. If both are cleared, show it as "Review" and do not propose deleting. If categories or memos differ between copies, point it out in one line so the user picks which to keep.
- **mismatches**:
  - *amount differs*: propose changing the YNAB amount to the bank amount and clearing. Likely causes: tip, currency conversion, typo. Split transactions must be edited in YNAB.
  - *several YNAB = one bank row* (or the reverse): totals match; propose clearing. Merging is optional, only if the user asks.
- **unmatched_uncleared**: there is no default. Ask per item: keep, clear, or delete. Offsetting pairs (charge and refund, net 0) are shown together; never call them duplicates. Use `--choose N=clear` or `--choose N=delete`.
- **missing_from_ynab**: the payee comes from history (bank description → payee used before), then name similarity, otherwise a new payee named after the cleaned bank description (flagged "new payee"). Category comes from the payee's history. Returns/inflows get no category; tell the user YNAB may apply the payee default and show what it saved.
- **pending**: newer than the bank file. Tell the user to check them against a newer download. No action.

## Step 3 — Balance check

Ask for the bank's **current posted balance** (not including pending, not the statement balance unless the file ends on the statement date).

```bash
python3 scripts/ynab.py balance --plan P --account A --bank-balance AMOUNT
```

The script handles the sign for credit cards and loans. If it does not match:
- Show the difference.
- Check, in order: deferred sets, `pending`, `cleared_not_on_bank`, and whether the bank file covers the whole period since the account last matched (the first rows of the bank file vs YNAB's earlier history).
- Go back to the set that explains the gap. Do not create a balance adjustment unless the user asks.

## Step 4 — Reconcile

When the balances match, offer:
```
  A) You do it   — YNAB → account → Reconcile → enter the bank balance (recommended: records the reconcile date)
  B) I do it     — mark all cleared transactions reconciled via the API (does not record the reconcile date)
```
B: `python3 scripts/ynab.py reconcile --plan P --account A` (dry run), then add `--yes` after approval.

## Step 5 — Summary

Diff the first snapshot against a final one and read `~/.cache/ynab-reconcile/<id>/actions.log`. Report:

| Set | Items | Done by | Result |
|---|---|---|---|

Then: before/after balances, deferred sets, pending items to check next time. Nothing else.

## Report formats

Set result:
```
| # | Date | Payee | Amount | Category | Result |
```
Balances (always before and after):
```
|           | Before | After |
| Balance   |        |       |
| Cleared   |        |       |
| Uncleared |        |       |
```
