#!/bin/bash
# One-off setup on contabo so Grafana can read WiFi data usage and payments for any time range.
# Run as: ssh -t contabo 'sudo bash ~/monitor-db-setup.sh'   (safe to run again)
#
# Grafana reaches Postgres through an SSH tunnel to the local socket, where Postgres trusts the Linux
# user "matthew" (peer auth), so no password is created or stored. That database user can read only the
# two views below: no phone numbers, customer names, MAC addresses, vouchers or payment references.
set -e
hostname

sudo -u postgres psql -p 5432 -d radius_db -v ON_ERROR_STOP=1 -q <<'SQL'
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

GRANT SELECT ON monitor.wifi_traffic, monitor.payments TO matthew;
SQL
echo "monitor views ready (read-only user: matthew): wifi_traffic, payments"
echo DONE
