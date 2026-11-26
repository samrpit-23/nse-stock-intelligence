# NSE Stock Intelligence — Phase 1 trial backend

## Setup
1. Create a private GitHub repository. Extract this ZIP and upload its contents, including `.github/workflows/backend.yml`, to the default branch. No market CSV or credentials belong in Git.
2. In Settings > Secrets and variables > Actions > Secrets, create `FINANCIAL_DB_URL` and `MARKET_DB_URL` using the respective Neon connection strings (include `sslmode=require`). Use the direct PostgreSQL URL for this trial.
3. Actions > NSE Backend > Run workflow > `init`, then `trial` (limit 10), then `health`. Run `universe` separately to verify exchange access. Run `monitor` to test integrated filings access.
4. Review errors and counts before setting repository variable `ENABLE_SCHEDULE=true`. Leave it unset during trial.

## Commands
`python pipeline.py init|trial|universe|backfill|prices|monitor|health --limit 10 --days 14` (choose one mode). Local runs require the two database URLs in environment variables.

Trial symbols are built in, not manually uploaded data. Their index membership remains Unverified until an official universe sync succeeds. Mainboard EQ series only in this initial adapter; other eligible security series are not yet covered. Universe sync refuses incomplete snapshots. Backfill and prices rotate through least-recently-attempted symbols. Scheduled prices currently update 10 symbols per run, NOT the full universe. Scale only after benchmarking, quota review and batching improvements. Scheduled workflows may be delayed or skipped. Monitor uses a rolling 14-day window; extended outages require manual workflow with larger days. No full checkpoint yet.

Financials use Yahoo available yearly and quarterly income, balance and cash-flow fields; INR raw units for INR reporters, not crores. Other currencies are not converted. Financial versions record observation times, not historical publication times. The result monitor uses an experimental NSE integrated-filing endpoint and stores raw metadata, attempts Yahoo refresh, and leaves events pending until official filing verification is implemented. HTTP 403 or schema changes must be investigated rather than bypassed. No full XBRL/PDF parser, Screener adapter, historical archive, valuation/DCF or ranking engine in this trial. No UI. Live network/database integration has not been tested by the author.

## Health queries (Neon SQL editor, financial database)
```sql
SELECT segment, count(*) FROM companies GROUP BY segment;
SELECT symbol, frequency, statement, count(*) FROM financials GROUP BY 1,2,3 ORDER BY 1,2,3;
SELECT * FROM sync_state ORDER BY last_attempt DESC;
SELECT symbol, payload, calculated_at FROM analytics;
SELECT symbol, announced_at, period_end, status, error FROM result_announcements ORDER BY announced_at DESC NULLS LAST;
```
Market database:
```sql
SELECT symbol, count(*), min(trading_date), max(trading_date) FROM daily_prices GROUP BY symbol;
```
