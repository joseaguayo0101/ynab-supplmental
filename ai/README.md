# ynab-reconcile

An agent skill ([Agent Skills](https://agentskills.io/specification) format) for reconciling a YNAB account against a bank activity CSV through the [YNAB API](https://api.ynab.com).

The agent matches the bank file to the YNAB account, sorts the results into sets, and works through them one set at a time with your approval. For each set you choose: the agent makes the changes, you make them in YNAB from a checklist (the agent verifies afterward), or a mix.

## Sets

| # | Set | Default action |
|---|---|---|
| 1 | On bank, uncleared in YNAB | Clear |
| 2 | Duplicates (bank has one, YNAB has two) | Delete the uncleared copy |
| 3 | Close matches that differ (amount, or one charge split across entries) | Fix amount and clear / clear |
| 4 | Uncleared in YNAB, not on bank | You decide per item |
| 5 | On bank, missing from YNAB | Add as cleared, using existing payees |

Then a balance check against the bank, and reconcile.

## Install

Copy or clone into a skills directory, for example:

```bash
git clone https://github.com/joseaguayo0101/ynab-supplmental /tmp/ynab-supplmental
cp -R /tmp/ynab-supplmental/ai ~/.pi/agent/skills/ynab-reconcile
# or ~/.agents/skills/ynab-reconcile for other Agent Skills clients
```

Requires Python 3 (standard library only) and a YNAB personal access token
(YNAB → Account Settings → Developer Settings → New Token).

## Token

The token is never printed or stored by the scripts. Point them at it with one of:

- `--token-file PATH` or `YNAB_TOKEN_FILE` (file should be `chmod 600`)
- `--keychain SERVICE` or `YNAB_KEYCHAIN_SERVICE` (macOS Keychain)
- `YNAB_TOKEN` environment variable

## Scripts

```bash
python3 scripts/ynab.py check                                   # token works, list plans
python3 scripts/ynab.py snapshot --plan P --account A           # full history -> JSON
python3 scripts/match.py run --snapshot SNAP --bank BANK.csv    # sort into sets
python3 scripts/match.py show --buckets B --set duplicates      # show one set
python3 scripts/ynab.py apply --buckets B --set duplicates --select 1,2        # dry run
python3 scripts/ynab.py apply --buckets B --set duplicates --select 1,2 --yes  # execute
python3 scripts/ynab.py checklist --buckets B --set duplicates  # manual checklist
python3 scripts/ynab.py verify --buckets B --set duplicates     # check manual changes
python3 scripts/ynab.py balance --plan P --account A --bank-balance 1234.56
```

Snapshots and logs are written to `~/.cache/ynab-reconcile/` (private). Saved defaults go to `~/.config/ynab-reconcile/config.json` (no secrets).

## Notes

- Bank CSV columns are detected automatically (common bank layouts); otherwise pass `--columns date=...,desc=...,amount=...` or `debit=...,credit=...`.
- Bank sign convention (charges negative or positive) is detected automatically.
- See `references/ynab-api.md` for API pitfalls (one-year default history, splits, transfers, payee default categories, rate limit).

Not affiliated with YNAB.
