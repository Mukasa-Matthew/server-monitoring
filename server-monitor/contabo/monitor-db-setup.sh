#!/bin/bash
# One-off setup on contabo so Grafana can read WiFi data usage, payments and sales finances for any time range.
# Run as: ssh -t contabo 'sudo bash ~/monitor-db-setup.sh'   (safe to run again)
#
# Grafana reaches Postgres through an SSH tunnel to the local socket, where Postgres trusts the Linux
# user "matthew" (peer auth), so no password is created or stored. That database user can read only the
# views below: no phone numbers, customer names, MAC addresses, vouchers or payment references.
# Repeat customers are counted with a plain customer number (1, 2, 3... in order of first purchase) that
# is made inside the database and cannot be turned back into a phone number from Grafana.
set -e
hostname

sudo -u postgres psql -p 5432 -d radius_db -v ON_ERROR_STOP=1 -1 -q <<'SQL'
DO $$BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'matthew') THEN CREATE ROLE matthew LOGIN; END IF;
END$$;
ALTER ROLE matthew SET default_transaction_read_only = on;
ALTER ROLE matthew SET statement_timeout = '20s';
GRANT CONNECT ON DATABASE radius_db TO matthew;
CREATE SCHEMA IF NOT EXISTS monitor AUTHORIZATION postgres;
GRANT USAGE ON SCHEMA monitor TO matthew;

-- WiFi data used: session times and byte counts only
CREATE OR REPLACE VIEW monitor.wifi_traffic AS
SELECT acctstarttime                                          AS started,
       coalesce(acctstoptime, acctupdatetime, acctstarttime) AS ended,
       coalesce(acctinputoctets, 0)                          AS upload,
       coalesce(acctoutputoctets, 0)                         AS download
  FROM public.radacct;

-- Payments: when, how much, status, network, router, package and business
CREATE OR REPLACE VIEW monitor.payments AS
SELECT t.created_at, t.completed_at, t.status, t.amount, coalesce(t.currency, 'UGX') AS currency,
       coalesce(t.network, 'unknown') AS network, coalesce(t.recheck_count, 0) AS recheck_count,
       coalesce(r.name, 'unknown') AS router, coalesce(p.name, 'unknown') AS package,
       coalesce(b.name, 'unknown') AS business,
       -- same rule as the collector: the provider never saw it and the app gave up, so nobody was charged
       (t.status = 'PENDING' AND coalesce(t.recheck_count, 0) >= 40 AND t.provider_transaction_id IS NULL
        AND t.provider_uuid IS NULL AND coalesce(t.notes, '') ILIKE 'Provider has no record%') AS abandoned
  FROM public.transactions t
  LEFT JOIN public.routers r ON r.id = t.router_id
  LEFT JOIN public.packages p ON p.id = t.package_id
  LEFT JOIN public.tenants b ON b.id = t.tenant_id;

-- Sales (successful payments only) with fees and net, for the finance and forecast dashboards
CREATE OR REPLACE VIEW monitor.sales AS
WITH s AS (
  SELECT t.*, coalesce(t.completed_at, t.created_at) AS paid,
         coalesce(nullif(t.phone, ''), nullif(t.client_mac, ''), 'tx' || t.id) AS who
    FROM public.transactions t WHERE t.status = 'SUCCESSFUL'),
c AS (
  SELECT who, min(paid) AS first_paid FROM s GROUP BY who),
n AS (
  SELECT who, first_paid, row_number() OVER (ORDER BY first_paid, who) AS customer_no FROM c)
SELECT s.paid                                                    AS paid_at,
       s.amount,
       coalesce(s.gateway_fee, 0)                                AS gateway_fee,
       coalesce(s.platform_fee, 0)                               AS platform_fee,
       coalesce(s.net_amount, s.amount - coalesce(s.gateway_fee, 0) - coalesce(s.platform_fee, 0)) AS net_amount,
       coalesce(s.currency, 'UGX')                               AS currency,
       coalesce(s.network, 'unknown')                            AS network,
       coalesce(r.name, 'unknown')                               AS router,
       coalesce(p.name, 'unknown')                               AS package,
       p.price                                                   AS package_price,
       coalesce(b.name, 'unknown')                               AS business,
       n.customer_no,
       (s.paid = n.first_paid)                                   AS first_purchase
  FROM s
  JOIN n ON n.who = s.who
  LEFT JOIN public.routers r ON r.id = s.router_id
  LEFT JOIN public.packages p ON p.id = s.package_id
  LEFT JOIN public.tenants b ON b.id = s.tenant_id;

-- Businesses: status, start date and monthly sales target
CREATE OR REPLACE VIEW monitor.businesses AS
SELECT name AS business, status, created_at, coalesce(monthly_sales_target, 0) AS monthly_target
  FROM public.tenants;

-- Routers: which business, when added, last seen
CREATE OR REPLACE VIEW monitor.routers AS
SELECT r.name AS router, coalesce(b.name, 'unknown') AS business, r.created_at, r.status, r.last_seen
  FROM public.routers r LEFT JOIN public.tenants b ON b.id = r.tenant_id;

-- Wallets: balances per business
CREATE OR REPLACE VIEW monitor.wallets AS
SELECT coalesce(b.name, 'unknown') AS business, w.currency, w.available_balance, w.pending_balance,
       w.reserved_balance, w.total_collected, w.total_fees, w.total_withdrawn, w.updated_at
  FROM public.wallet_accounts w LEFT JOIN public.tenants b ON b.id = w.tenant_id;

-- Withdrawals: when, how much, fee, status (no phone numbers or references)
CREATE OR REPLACE VIEW monitor.withdrawals AS
SELECT w.created_at, w.completed_at, w.status, w.amount, coalesce(w.fee, 0) AS fee,
       coalesce(w.network, 'unknown') AS network, coalesce(b.name, 'unknown') AS business
  FROM public.withdrawal_requests w LEFT JOIN public.tenants b ON b.id = w.tenant_id;

GRANT SELECT ON monitor.wifi_traffic, monitor.payments, monitor.sales, monitor.businesses,
                monitor.routers, monitor.wallets, monitor.withdrawals TO matthew;
SQL
echo "monitor views ready (read-only user: matthew): wifi_traffic, payments, sales, businesses, routers, wallets, withdrawals"
echo DONE
