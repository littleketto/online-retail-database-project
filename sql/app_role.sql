-- Owner: Emirhan Ulu (ulue23)
-- =========================================================
-- Least-privilege application role (PostgreSQL 16, psql only)
--
-- Creates the non-superuser role the Flask app connects with. Run it as the
-- superuser, after schema.sql. Name and password come from APP_DB_USER and
-- APP_DB_PASSWORD in the environment of psql.
--
-- Docker runs this file once, when the data volume is first created. It is safe
-- to re-run, e.g. to change the password or after adding objects to schema.sql.
-- New tables are not covered automatically: add them to the grants below.
-- =========================================================

\set ON_ERROR_STOP on
\set app_user retail_app
\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD

BEGIN;

SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

ALTER ROLE :"app_user" WITH
    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'app_password';

ALTER ROLE :"app_user" SET statement_timeout = '10s';
ALTER ROLE :"app_user" SET idle_in_transaction_session_timeout = '30s';

-- Start from zero so that re-running also removes grants dropped from this file
REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC, :"app_user";
REVOKE ALL ON SCHEMA public FROM PUBLIC, :"app_user";
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, :"app_user";
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, :"app_user";
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC, :"app_user";

GRANT CONNECT ON DATABASE :"DBNAME" TO :"app_user";
GRANT USAGE ON SCHEMA public TO :"app_user";

GRANT SELECT, INSERT, UPDATE, DELETE ON
    customers, suppliers, categories, products, order_items,
    shipments, reviews, payments, product_images, users
TO :"app_user";

-- orders.total_amount is maintained exclusively by fn_sync_order_total() (SECURITY DEFINER)
GRANT SELECT, INSERT, DELETE ON orders TO :"app_user";
GRANT UPDATE (customer_id, invoice_no, order_date, order_status, payment_method, shipping_address)
    ON orders TO :"app_user";

-- The audit trail is read-only for the application; fn_audit_log() runs as SECURITY DEFINER
-- so retail_app cannot forge audit_logs rows directly.
GRANT SELECT ON audit_logs TO :"app_user";

GRANT SELECT ON
    v_customer_lifetime_value, v_product_performance, v_supplier_overview
TO :"app_user";

-- SERIAL columns call nextval() on insert
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO :"app_user";
-- seed_data.py inserts explicit customer ids and then calls setval()
GRANT UPDATE ON SEQUENCE customers_customer_id_seq TO :"app_user";

-- fn_sync_order_total() and fn_audit_log() need no grant: triggers fire without EXECUTE
GRANT EXECUTE ON FUNCTION fn_customer_tier(INTEGER) TO :"app_user";

COMMIT;
