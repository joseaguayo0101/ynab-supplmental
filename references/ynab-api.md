# YNAB API facts that matter for reconciliation

Source: https://api.ynab.com (OpenAPI spec: https://api.ynab.com/papi/open_api_spec.yaml)

## Basics
- Base URL `https://api.ynab.com/v1`. Auth header `Authorization: Bearer <token>`.
- Personal access tokens do not expire. They can be revoked in YNAB → Account Settings → Developer Settings.
- Rate limit: **200 requests per hour per token**, rolling window. Over the limit → HTTP 429.
- Paths use `/plans/{plan_id}/...` (renamed from `/budgets/` in v1.79; old paths still work).

## Data
- Amounts are **milliunits**: 1000 = 1.00. Outflows are negative, inflows positive.
- On credit cards and loans, YNAB stores the amount owed as a **negative** balance. Banks usually show it positive.
- Dates are ISO `YYYY-MM-DD`. Future-dated regular transactions are not allowed (use scheduled transactions).
- `cleared` is one of `uncleared`, `cleared`, `reconciled`.
- Responses include `null` for empty fields; deleted items appear with `deleted: true` in delta responses.

## Pitfalls seen in practice
- **Transaction lists return only about the last year by default.** Always pass `since_date` (the scripts use `1970-01-01`), or balance math will not add up.
- **YNAB CSV exports list split transactions as one row per split line.** The API returns one parent with `subtransactions`. Compare totals, not row counts.
- **Split amounts cannot be changed through the API.** Edit those in YNAB.
- **Deleting a transfer deletes both sides.**
- **Creating a transaction can apply the payee's default category** (`categorization: fixed`), even when no category was sent. Always report the saved category.
- `payee_name` matches an existing payee regardless of case. A new name creates a new payee.
- A `payee_name` starting with `Transfer : ` is a transfer payee; do not use it for regular transactions.

## Endpoints used
| Purpose | Call |
|---|---|
| Check token | `GET /user` |
| Plans | `GET /plans` |
| Accounts | `GET /plans/{plan}/accounts`, `GET /plans/{plan}/accounts/{account}` |
| Full account history | `GET /plans/{plan}/accounts/{account}/transactions?since_date=1970-01-01` |
| Payees | `GET /plans/{plan}/payees` |
| Categories | `GET /plans/{plan}/categories` |
| Update many (clear, amount) | `PATCH /plans/{plan}/transactions` body `{"transactions":[{"id":..,"cleared":"cleared"}]}` |
| Create many | `POST /plans/{plan}/transactions` body `{"transactions":[{...}]}` |
| Delete one | `DELETE /plans/{plan}/transactions/{id}` |

## Reconciling
- The YNAB app's **Reconcile** button marks cleared transactions reconciled, records the reconcile date, and creates a balance adjustment if needed.
- The API can set `cleared: "reconciled"` but does **not** record the reconcile date or create an adjustment. Prefer the app's button. `ynab.py reconcile` is the API fallback.
