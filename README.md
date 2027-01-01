# ynab-supplmental

Tools that supplement [YNAB](https://www.ynab.com).

## ynab_projection (this directory)

A browser-based what-if planner. Drop in a YNAB register export (CSV) and it projects your next 12 months of savings from your last 12 months of spending, by category.

- Every category with spending in the file is included. Transfers between accounts (credit card payments, savings, loans) are not counted as expenses.
- Sankey diagram of money flow: income sources → total income → where it went (spending, moved to savings, credit card payments, left in account) → categories and savings accounts → top 4 payees. Every column is sorted largest to smallest, and anything at or below 2% of income is grouped into "Other" (hover to see what's inside). Toggle between the last 12 months and the projected scenario.
- Category table sorted highest to lowest by default; click any column header to re-sort
- Savings categories (e.g. "Savings", "Emergency fund") are treated as money set aside, not spending
- Move each category up or down by a percentage and see the savings impact right away
- Mark categories as Fixed, Flexible, One-time or Exclude
- Settings for a raise, extra expected income, flexible-spending trims, inflation, and planned or unexpected events (repairs, windfalls, months without pay)
- One-click scenarios, a pinned baseline for comparison, goal tracking, and CSV export

**Run it:** open `index.html` in a browser. There's no install or build step. Your file is processed locally and never uploaded. Chart.js loads from a CDN (the Sankey is drawn natively), so the page needs an internet connection.

| File | Purpose |
|---|---|
| `index.html` | User interface |
| `engine.js` | Parsing and projection logic, with no browser dependencies (also runs in Node) |

## ai/

The `ynab-reconcile` agent skill: it reconciles a YNAB account against a bank CSV through the YNAB API. See [`ai/README.md`](ai/README.md).
