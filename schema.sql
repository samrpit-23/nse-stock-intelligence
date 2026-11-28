CREATE TABLE IF NOT EXISTS companies(symbol text PRIMARY KEY, name text, isin text, segment text NOT NULL, active boolean DEFAULT true, eligible boolean, eligibility_reason text, updated_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS financials(symbol text, frequency text, statement text, period_end date, metric text, value double precision NOT NULL, source text NOT NULL, fetched_at timestamptz DEFAULT now(), PRIMARY KEY(symbol,frequency,statement,period_end,metric,source));
CREATE TABLE IF NOT EXISTS financial_versions(symbol text, frequency text, statement text, period_end date, metric text, value double precision NOT NULL, source text, observed_at timestamptz DEFAULT now(), PRIMARY KEY(symbol,frequency,statement,period_end,metric,source,observed_at));
CREATE TABLE IF NOT EXISTS company_profiles(symbol text PRIMARY KEY, payload jsonb, fetched_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS result_announcements(event_id text PRIMARY KEY, symbol text NOT NULL, announced_at timestamptz, period_end date, payload jsonb NOT NULL, status text DEFAULT 'pending', checked_at timestamptz, error text);
CREATE INDEX IF NOT EXISTS result_date_idx ON result_announcements(announced_at DESC);
CREATE TABLE IF NOT EXISTS analytics(symbol text PRIMARY KEY, payload jsonb, calculated_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS sync_state(symbol text, task text, last_success timestamptz, last_attempt timestamptz DEFAULT now(), error text, PRIMARY KEY(symbol,task));
CREATE TABLE IF NOT EXISTS valuation_latest(symbol text PRIMARY KEY, payload jsonb NOT NULL, calculated_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS valuation_history(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, symbol text NOT NULL, payload jsonb NOT NULL, calculated_at timestamptz DEFAULT now());
CREATE INDEX IF NOT EXISTS valuation_history_symbol_date ON valuation_history(symbol,calculated_at DESC);
CREATE OR REPLACE VIEW stock_rankings AS
SELECT c.symbol,c.segment,c.eligible, v.calculated_at,
(v.payload->>'price')::double precision AS price,
(v.payload->>'fair_value')::double precision AS fair_value,
(v.payload->>'upside_pct')::double precision AS upside_pct,
(v.payload->'ranking'->>'score')::double precision AS score,
v.payload->>'status' AS valuation_status,v.payload->>'method' AS method,v.payload->>'reason' AS reason,
(SELECT max(announced_at) FROM result_announcements r WHERE r.symbol=c.symbol) AS latest_result_at
FROM companies c JOIN valuation_latest v USING(symbol) WHERE c.active;
