-- Owner: Ozan Şahingöz (Ozian12125, sahingoz23)
-- Contributors: Emirhan Ulu (ulue23), Çağdaş Candan (littleketto), Özkan Öztürk (ozturkom22)
-- =========================================================
-- Online Retail II - Master DDL (PostgreSQL 16)
-- =========================================================

-- The named ck_* constraints below are repeated in the upgrade block after the users table,
-- which adds them to existing databases. Change both places together.

-- Ozan Şahingöz: customers & orders

CREATE TABLE IF NOT EXISTS customers (
    customer_id        SERIAL PRIMARY KEY,
    first_name         VARCHAR(50)  NOT NULL,
    last_name          VARCHAR(50)  NOT NULL,
    email              VARCHAR(120) NOT NULL UNIQUE,
    phone              VARCHAR(30),
    city               VARCHAR(60),
    country            VARCHAR(60)  NOT NULL,
    registration_date  TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_customers_first_name CHECK (length(trim(first_name)) > 0),
    CONSTRAINT ck_customers_last_name CHECK (length(trim(last_name)) > 0),
    CONSTRAINT ck_customers_email CHECK (email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    CONSTRAINT ck_customers_country CHECK (length(trim(country)) > 0)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id          SERIAL PRIMARY KEY,
    customer_id       INTEGER        NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    invoice_no        VARCHAR(20)    NOT NULL UNIQUE,
    order_date        TIMESTAMPTZ    NOT NULL DEFAULT CURRENT_TIMESTAMP
                      CHECK (order_date >= '2000-01-01' AND order_date <= '2100-01-01'),
    order_status      VARCHAR(20)    NOT NULL DEFAULT 'Pending'
                      CHECK (order_status IN ('Pending', 'Processing', 'Shipped', 'Delivered', 'Cancelled')),
    payment_method    VARCHAR(30)    NOT NULL
                      CHECK (payment_method IN ('Credit Card', 'Bank Transfer', 'PayPal')),
    shipping_address  TEXT           NOT NULL,
    -- Deliberate denormalization: this is SUM(order_items.line_total), stored because order lists,
    -- dashboards, reports and fn_customer_tier() read it far more often than items change. It
    -- cannot be a generated column, as those only see their own row. trg_order_items_sync_total
    -- recalculates it on every item change. Only an order that never had items keeps an entered amount.
    total_amount      NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    CONSTRAINT ck_orders_invoice_no CHECK (length(trim(invoice_no)) > 0),
    CONSTRAINT ck_orders_shipping_address CHECK (length(trim(shipping_address)) > 0),
    CONSTRAINT ck_orders_total_amount CHECK (total_amount >= 0),
    -- Target of the composite foreign key on payments
    CONSTRAINT uq_orders_order_customer UNIQUE (order_id, customer_id)
);

-- Özkan Öztürk: suppliers (required before products, which references it)

CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id     SERIAL PRIMARY KEY,
    company_name    VARCHAR(120) NOT NULL UNIQUE,
    contact_name    VARCHAR(80)  NOT NULL,
    contact_email   VARCHAR(120) NOT NULL UNIQUE,
    contact_phone   VARCHAR(30),
    country         VARCHAR(60)  NOT NULL,
    lead_time_days  INTEGER      NOT NULL DEFAULT 7 CHECK (lead_time_days >= 0),
    CONSTRAINT ck_suppliers_company_name CHECK (length(trim(company_name)) > 0),
    CONSTRAINT ck_suppliers_contact_name CHECK (length(trim(contact_name)) > 0),
    CONSTRAINT ck_suppliers_contact_email CHECK (contact_email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    CONSTRAINT ck_suppliers_country CHECK (length(trim(country)) > 0)
);

-- Emirhan Ulu: categories; Çağdaş Candan: products

CREATE TABLE IF NOT EXISTS categories (
    category_id    SERIAL PRIMARY KEY,
    category_name  VARCHAR(60)  NOT NULL UNIQUE,
    description    TEXT,
    department     VARCHAR(50)  NOT NULL,
    tax_rate       NUMERIC(4, 2) NOT NULL DEFAULT 0.18,
    display_order  INTEGER      NOT NULL DEFAULT 0,
    is_active      BOOLEAN      NOT NULL DEFAULT TRUE,
    CONSTRAINT ck_categories_category_name CHECK (length(trim(category_name)) > 0),
    CONSTRAINT ck_categories_department CHECK (length(trim(department)) > 0),
    CONSTRAINT ck_categories_tax_rate CHECK (tax_rate BETWEEN 0 AND 1)
);

CREATE TABLE IF NOT EXISTS products (
    product_id      SERIAL PRIMARY KEY,
    category_id     INTEGER        NOT NULL REFERENCES categories(category_id) ON DELETE RESTRICT,
    supplier_id     INTEGER        NOT NULL REFERENCES suppliers(supplier_id) ON DELETE RESTRICT,
    stock_code      VARCHAR(30)    NOT NULL UNIQUE,
    product_name    VARCHAR(150)   NOT NULL,
    description     TEXT,
    unit_price      NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    stock_quantity  INTEGER        NOT NULL DEFAULT 0 CHECK (stock_quantity >= 0),
    CONSTRAINT ck_products_stock_code CHECK (length(trim(stock_code)) > 0),
    CONSTRAINT ck_products_product_name CHECK (length(trim(product_name)) > 0)
);

-- Çağdaş Candan: order_items

CREATE TABLE IF NOT EXISTS order_items (
    item_id        SERIAL PRIMARY KEY,
    order_id       INTEGER        NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    product_id     INTEGER        NOT NULL REFERENCES products(product_id) ON DELETE RESTRICT,
    quantity       INTEGER        NOT NULL CHECK (quantity > 0),
    unit_price     NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    discount_rate  NUMERIC(4, 2)  NOT NULL DEFAULT 0.00,
    -- Derived by the database, so it can never contradict the columns it depends on
    line_total     NUMERIC(10, 2)
                   GENERATED ALWAYS AS (ROUND(quantity * unit_price * (1 - discount_rate), 2)) STORED
                   NOT NULL,
    item_notes     TEXT,
    CONSTRAINT ck_order_items_discount_rate CHECK (discount_rate BETWEEN 0 AND 1),
    CONSTRAINT ck_order_items_line_total CHECK (line_total >= 0),
    CONSTRAINT uq_order_items_order_product UNIQUE (order_id, product_id)
);

-- Çağdaş Candan: shipments

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id         SERIAL PRIMARY KEY,
    order_id            INTEGER       NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    carrier_name        VARCHAR(50)   NOT NULL
                        CHECK (carrier_name IN ('DHL', 'FedEx', 'UPS', 'Royal Mail')),
    tracking_number     VARCHAR(50)   NOT NULL UNIQUE,
    shipping_date       DATE          NOT NULL
                        CHECK (shipping_date >= '2000-01-01' AND shipping_date <= '2100-01-01'),
    estimated_delivery  DATE,
    shipping_cost       NUMERIC(8, 2) NOT NULL DEFAULT 0.00 CHECK (shipping_cost >= 0),
    shipment_status     VARCHAR(30)   NOT NULL DEFAULT 'Preparing'
                        CHECK (shipment_status IN ('Preparing', 'In Transit', 'Delivered', 'Returned')),
    CONSTRAINT ck_shipments_tracking_number CHECK (length(trim(tracking_number)) > 0),
    CONSTRAINT ck_shipments_estimated_delivery CHECK (
        estimated_delivery IS NULL OR shipping_date IS NULL OR estimated_delivery >= shipping_date
    )
);

-- Özkan Öztürk: reviews

CREATE TABLE IF NOT EXISTS reviews (
    review_id     SERIAL PRIMARY KEY,
    product_id    INTEGER      NOT NULL REFERENCES products(product_id) ON DELETE CASCADE,
    customer_id   INTEGER      NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
    rating        INTEGER      NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_title  VARCHAR(100) NOT NULL,
    review_text   TEXT         NOT NULL,
    review_date   TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_approved   BOOLEAN      NOT NULL DEFAULT TRUE,
    CONSTRAINT ck_reviews_review_title CHECK (length(trim(review_title)) > 0),
    CONSTRAINT ck_reviews_review_text CHECK (length(trim(review_text)) > 0),
    CONSTRAINT uq_reviews_product_customer UNIQUE (product_id, customer_id)
);

-- Emirhan Ulu: payments

CREATE TABLE IF NOT EXISTS payments (
    payment_id      SERIAL PRIMARY KEY,
    order_id        INTEGER        NOT NULL,
    customer_id     INTEGER        NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    transaction_ref VARCHAR(60)    NOT NULL UNIQUE,
    payment_date    TIMESTAMPTZ    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    amount          NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    currency        VARCHAR(10)    NOT NULL DEFAULT 'GBP',
    payment_status VARCHAR(20)    NOT NULL DEFAULT 'Completed'
                    CHECK (payment_status IN ('Pending', 'Completed', 'Failed', 'Refunded')),
    notes           TEXT,
    CONSTRAINT ck_payments_transaction_ref CHECK (length(trim(transaction_ref)) > 0),
    -- Order totals are in GBP, so payments must be too: amounts are summed and compared with them
    CONSTRAINT ck_payments_currency CHECK (currency = 'GBP'),
    -- A payment belongs to the customer of its order, and an order with payments cannot be deleted
    CONSTRAINT fk_payments_order_customer FOREIGN KEY (order_id, customer_id)
        REFERENCES orders (order_id, customer_id) ON DELETE RESTRICT
);

-- Upgrade databases whose payments still use the old single-column ON DELETE CASCADE key.
-- The block is atomic and does nothing once the constraints exist.
DO $$
DECLARE
    v_fixed INTEGER;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'orders'::regclass AND conname = 'uq_orders_order_customer'
    ) THEN
        ALTER TABLE orders
            ADD CONSTRAINT uq_orders_order_customer UNIQUE (order_id, customer_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'payments'::regclass AND conname = 'fk_payments_order_customer'
    ) THEN
        ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_order_id_fkey;

        -- Mismatched rows would violate the new key; the order decides who the customer is.
        UPDATE payments p
        SET customer_id = o.customer_id
        FROM orders o
        WHERE o.order_id = p.order_id AND p.customer_id <> o.customer_id;
        GET DIAGNOSTICS v_fixed = ROW_COUNT;
        IF v_fixed > 0 THEN
            RAISE NOTICE 'Reassigned % payment(s) to the customer of their order', v_fixed;
        END IF;

        ALTER TABLE payments
            ADD CONSTRAINT fk_payments_order_customer FOREIGN KEY (order_id, customer_id)
            REFERENCES orders (order_id, customer_id) ON DELETE RESTRICT;
    END IF;
END;
$$;

-- Upgrade databases whose payments still allow EUR and USD. Only the label is corrected: the
-- amounts were copied from GBP order totals and never converted, so they already are in GBP.
-- The block is atomic and does nothing once the constraint exists.
DO $$
DECLARE
    v_fixed INTEGER;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'payments'::regclass AND conname = 'ck_payments_currency'
    ) THEN
        ALTER TABLE payments DROP CONSTRAINT IF EXISTS payments_currency_check;
        ALTER TABLE payments ALTER COLUMN currency SET DEFAULT 'GBP';

        UPDATE payments SET currency = 'GBP' WHERE currency <> 'GBP';
        GET DIAGNOSTICS v_fixed = ROW_COUNT;
        IF v_fixed > 0 THEN
            RAISE NOTICE 'Relabelled % payment(s) as GBP', v_fixed;
        END IF;

        ALTER TABLE payments ADD CONSTRAINT ck_payments_currency CHECK (currency = 'GBP');
    END IF;
END;
$$;

-- Extra Table: audit_logs

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id      SERIAL PRIMARY KEY,
    table_name  VARCHAR(50) NOT NULL,
    operation   VARCHAR(10) NOT NULL
                CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    record_id   INTEGER,
    changed_by  VARCHAR(50) DEFAULT CURRENT_USER,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    details     TEXT
);

-- Upgrade tables whose default still attributed unknown changes to 'admin'.
ALTER TABLE audit_logs ALTER COLUMN changed_by SET DEFAULT CURRENT_USER;

-- Extra Table: product_images (PostgreSQL BYTEA BLOB storage; the only place images are kept)

CREATE TABLE IF NOT EXISTS product_images (
    image_id    SERIAL PRIMARY KEY,
    product_id  INTEGER      NOT NULL UNIQUE REFERENCES products(product_id) ON DELETE CASCADE,
    filename    VARCHAR(255) NOT NULL,
    mime_type   VARCHAR(50)  NOT NULL
                CHECK (mime_type IN ('image/png', 'image/jpeg', 'image/webp')),
    file_size   INTEGER      NOT NULL CHECK (file_size > 0 AND file_size <= 5242880),
    image_data  BYTEA        NOT NULL,
    uploaded_at TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Upgrade databases whose products still name a second copy of the image on disk.
-- The column stays while it is the only trace of an image that is missing from product_images.
DO $$
DECLARE
    v_disk_only INTEGER;
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'products'::regclass AND attname = 'image_filename' AND NOT attisdropped
    ) THEN
        SELECT COUNT(*) INTO v_disk_only
        FROM products p
        WHERE p.image_filename <> ''
          AND NOT EXISTS (SELECT 1 FROM product_images pi WHERE pi.product_id = p.product_id);

        IF v_disk_only > 0 THEN
            RAISE WARNING 'products.image_filename was kept: % product(s) have an image only on disk. '
                'Upload these images again or clear the column, then re-run this file', v_disk_only;
        ELSE
            ALTER TABLE products DROP COLUMN image_filename;
        END IF;
    END IF;
END;
$$;

-- Upgrade databases whose order_items.line_total is still written by the application.
-- PostgreSQL 16 cannot turn an existing column into a generated one, so it is replaced. Views that
-- use it are redefined in place instead of being dropped, which keeps their grants. The block is
-- atomic and does nothing once the column is generated. ck_order_items_line_total is dropped with
-- the old column and added again by the ck_* block below, which therefore has to come later.
DO $$
DECLARE
    v_view  RECORD;
    v_fixed INTEGER;
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'order_items'::regclass AND attname = 'line_total' AND attgenerated = ''
    ) THEN
        ALTER TABLE order_items RENAME COLUMN line_total TO line_total_old;
        ALTER TABLE order_items
            ADD COLUMN line_total NUMERIC(10, 2)
            GENERATED ALWAYS AS (ROUND(quantity * unit_price * (1 - discount_rate), 2)) STORED
            NOT NULL;

        -- No item row is updated here, so the order totals of corrected lines are synced by hand.
        UPDATE orders o
        SET total_amount = (SELECT SUM(oi.line_total) FROM order_items oi WHERE oi.order_id = o.order_id)
        WHERE o.order_id IN (
            SELECT order_id FROM order_items WHERE line_total <> line_total_old
        );
        GET DIAGNOSTICS v_fixed = ROW_COUNT;
        IF v_fixed > 0 THEN
            RAISE NOTICE 'Recalculated % order(s) with inconsistent line totals', v_fixed;
        END IF;

        -- The rename made these views follow the old column; point them to the new one.
        FOR v_view IN
            SELECT DISTINCT c.oid AS view_oid
            FROM pg_depend d
            JOIN pg_rewrite r ON r.oid = d.objid
            JOIN pg_class c ON c.oid = r.ev_class
            JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
            WHERE d.classid = 'pg_rewrite'::regclass
              AND d.refclassid = 'pg_class'::regclass
              AND d.refobjid = 'order_items'::regclass
              AND a.attname = 'line_total_old'
              AND c.relkind = 'v'
        LOOP
            EXECUTE format(
                'CREATE OR REPLACE VIEW %s AS %s',
                v_view.view_oid::regclass,
                replace(pg_get_viewdef(v_view.view_oid), 'line_total_old', 'line_total')
            );
        END LOOP;

        ALTER TABLE order_items DROP COLUMN line_total_old;
    END IF;
END;
$$;

-- Extra Table: users (Application accounts with hashed passwords)

CREATE TABLE IF NOT EXISTS users (
    user_id        SERIAL PRIMARY KEY,
    username       VARCHAR(50)  NOT NULL UNIQUE,
    email          VARCHAR(120) NOT NULL UNIQUE,
    password_hash  VARCHAR(255) NOT NULL,
    role           VARCHAR(20)  NOT NULL DEFAULT 'staff'
                   CHECK (role IN ('admin', 'staff', 'viewer')),
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    session_version INTEGER     NOT NULL DEFAULT 1,
    CONSTRAINT ck_users_username CHECK (length(trim(username)) > 0),
    CONSTRAINT ck_users_email CHECK (email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$')
);

-- Upgrade tables created before session_version existed. Incrementing it ends a user's open sessions.
ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 1;

-- Upgrade tables created before the ck_* constraints existed; existing constraints are skipped.
-- Rows that break a rule are not changed: the block fails, names the constraint and adds nothing,
-- so that the data can be corrected by hand first.
DO $$
DECLARE
    v_check RECORD;
BEGIN
    FOR v_check IN
        SELECT * FROM (VALUES
            ('customers', 'ck_customers_first_name', 'length(trim(first_name)) > 0'),
            ('customers', 'ck_customers_last_name', 'length(trim(last_name)) > 0'),
            ('customers', 'ck_customers_email', $ck$email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'$ck$),
            ('customers', 'ck_customers_country', 'length(trim(country)) > 0'),
            ('orders', 'ck_orders_invoice_no', 'length(trim(invoice_no)) > 0'),
            ('orders', 'ck_orders_shipping_address', 'length(trim(shipping_address)) > 0'),
            ('orders', 'ck_orders_total_amount', 'total_amount >= 0'),
            ('suppliers', 'ck_suppliers_company_name', 'length(trim(company_name)) > 0'),
            ('suppliers', 'ck_suppliers_contact_name', 'length(trim(contact_name)) > 0'),
            ('suppliers', 'ck_suppliers_contact_email', $ck$contact_email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'$ck$),
            ('suppliers', 'ck_suppliers_country', 'length(trim(country)) > 0'),
            ('categories', 'ck_categories_category_name', 'length(trim(category_name)) > 0'),
            ('categories', 'ck_categories_department', 'length(trim(department)) > 0'),
            ('categories', 'ck_categories_tax_rate', 'tax_rate BETWEEN 0 AND 1'),
            ('products', 'ck_products_stock_code', 'length(trim(stock_code)) > 0'),
            ('products', 'ck_products_product_name', 'length(trim(product_name)) > 0'),
            ('order_items', 'ck_order_items_discount_rate', 'discount_rate BETWEEN 0 AND 1'),
            ('order_items', 'ck_order_items_line_total', 'line_total >= 0'),
            ('shipments', 'ck_shipments_tracking_number', 'length(trim(tracking_number)) > 0'),
            ('shipments', 'ck_shipments_estimated_delivery',
             'estimated_delivery IS NULL OR shipping_date IS NULL OR estimated_delivery >= shipping_date'),
            ('reviews', 'ck_reviews_review_title', 'length(trim(review_title)) > 0'),
            ('reviews', 'ck_reviews_review_text', 'length(trim(review_text)) > 0'),
            ('payments', 'ck_payments_transaction_ref', 'length(trim(transaction_ref)) > 0'),
            ('payments', 'ck_payments_currency', $ck$currency = 'GBP'$ck$),
            ('users', 'ck_users_username', 'length(trim(username)) > 0'),
            ('users', 'ck_users_email', $ck$email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'$ck$)
        ) AS checks (table_name, constraint_name, expression)
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = v_check.table_name::regclass AND conname = v_check.constraint_name
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I ADD CONSTRAINT %I CHECK (%s)',
                v_check.table_name, v_check.constraint_name, v_check.expression
            );
        END IF;
    END LOOP;
END;
$$;

-- Upgrade tables created before these unique constraints existed; existing ones are skipped.
-- Duplicate rows are not removed: the block fails and names them, so they can be merged by hand.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'order_items'::regclass AND conname = 'uq_order_items_order_product'
    ) THEN
        ALTER TABLE order_items
            ADD CONSTRAINT uq_order_items_order_product UNIQUE (order_id, product_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'reviews'::regclass AND conname = 'uq_reviews_product_customer'
    ) THEN
        ALTER TABLE reviews
            ADD CONSTRAINT uq_reviews_product_customer UNIQUE (product_id, customer_id);
    END IF;
END;
$$;

-- =========================================================
-- Indexes for Foreign Keys & Common Query Patterns
-- =========================================================

-- The UNIQUE constraint on email is case-sensitive; this index also rejects A@x.com next to a@x.com.
CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_lower_email ON customers (LOWER(email));

CREATE INDEX IF NOT EXISTS idx_orders_customer_id      ON orders (customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_order_status     ON orders (order_status);
CREATE INDEX IF NOT EXISTS idx_orders_order_date       ON orders (order_date);

CREATE INDEX IF NOT EXISTS idx_products_category_id    ON products (category_id);
CREATE INDEX IF NOT EXISTS idx_products_supplier_id    ON products (supplier_id);

-- Redundant indexes removed (C9): order_items(order_id), reviews(product_id),
-- product_images(product_id), and users(username) are already covered by UNIQUE constraints.
CREATE INDEX IF NOT EXISTS idx_order_items_product_id  ON order_items (product_id);

CREATE INDEX IF NOT EXISTS idx_shipments_order_id      ON shipments (order_id);
CREATE INDEX IF NOT EXISTS idx_shipments_status        ON shipments (shipment_status);

CREATE INDEX IF NOT EXISTS idx_reviews_customer_id     ON reviews (customer_id);

CREATE INDEX IF NOT EXISTS idx_payments_order_id       ON payments (order_id);
CREATE INDEX IF NOT EXISTS idx_payments_customer_id    ON payments (customer_id);
CREATE INDEX IF NOT EXISTS idx_payments_status         ON payments (payment_status);
CREATE INDEX IF NOT EXISTS idx_payments_date           ON payments (payment_date);

CREATE INDEX IF NOT EXISTS idx_audit_logs_table_name   ON audit_logs (table_name);
CREATE INDEX IF NOT EXISTS idx_audit_logs_changed_at   ON audit_logs (changed_at);

-- Trigram GIN indexes for ILIKE '%...%' text search performance (C3)
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS idx_products_name_trgm       ON products  USING GIN (product_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_products_code_trgm       ON products  USING GIN (stock_code gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_customers_fname_trgm     ON customers USING GIN (first_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_customers_lname_trgm     ON customers USING GIN (last_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_customers_email_trgm     ON customers USING GIN (email gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_orders_invoice_trgm      ON orders    USING GIN (invoice_no gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_shipments_tracking_trgm  ON shipments USING GIN (tracking_number gin_trgm_ops);
-- Logins match LOWER(username), so names differing only in case must not coexist.
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_lower_username ON users (LOWER(username));

-- =========================================================
-- Analytical SQL Views (Pre-aggregated to prevent join fan-out)
-- =========================================================

CREATE OR REPLACE VIEW v_customer_lifetime_value AS
SELECT
    c.customer_id,
    c.first_name || ' ' || c.last_name AS full_name,
    c.email,
    c.city,
    c.country,
    c.registration_date,
    COALESCE(o.order_count, 0) AS order_count,
    COALESCE(o.completed_order_count, 0) AS completed_order_count,
    COALESCE(o.total_spent, 0.00)::NUMERIC(12, 2) AS total_spent,
    COALESCE(o.avg_order_value, 0.00)::NUMERIC(10, 2) AS avg_order_value,
    o.first_order_date,
    o.last_order_date,
    COALESCE(r.review_count, 0) AS review_count
FROM customers c
LEFT JOIN (
    SELECT
        customer_id,
        COUNT(*) AS order_count,
        COUNT(*) FILTER (WHERE order_status <> 'Cancelled') AS completed_order_count,
        COALESCE(SUM(total_amount) FILTER (WHERE order_status <> 'Cancelled'), 0.00) AS total_spent,
        COALESCE(AVG(total_amount) FILTER (WHERE order_status <> 'Cancelled'), 0.00) AS avg_order_value,
        MIN(order_date) AS first_order_date,
        MAX(order_date) AS last_order_date
    FROM orders
    GROUP BY customer_id
) o ON o.customer_id = c.customer_id
LEFT JOIN (
    SELECT
        customer_id,
        COUNT(*) AS review_count
    FROM reviews
    GROUP BY customer_id
) r ON r.customer_id = c.customer_id;

CREATE OR REPLACE VIEW v_product_performance AS
SELECT
    p.product_id,
    p.stock_code,
    p.product_name,
    c.category_name,
    c.department,
    s.company_name AS supplier_name,
    p.unit_price,
    p.stock_quantity,
    COALESCE(sales.units_sold, 0) AS units_sold,
    COALESCE(sales.total_revenue, 0.00)::NUMERIC(12, 2) AS total_revenue,
    COALESCE(sales.order_count, 0) AS order_count,
    COALESCE(rev.review_count, 0) AS review_count,
    rev.avg_rating
FROM products p
JOIN categories c ON c.category_id = p.category_id
JOIN suppliers s ON s.supplier_id = p.supplier_id
LEFT JOIN (
    SELECT
        oi.product_id,
        SUM(oi.quantity) AS units_sold,
        SUM(oi.line_total) AS total_revenue,
        COUNT(DISTINCT oi.order_id) AS order_count
    FROM order_items oi
    JOIN orders o ON o.order_id = oi.order_id
    WHERE o.order_status <> 'Cancelled'
    GROUP BY oi.product_id
) sales ON sales.product_id = p.product_id
LEFT JOIN (
    SELECT
        product_id,
        COUNT(*) AS review_count,
        ROUND(AVG(rating)::NUMERIC, 2) AS avg_rating
    FROM reviews
    WHERE is_approved = TRUE
    GROUP BY product_id
) rev ON rev.product_id = p.product_id;

CREATE OR REPLACE VIEW v_supplier_overview AS
SELECT
    s.supplier_id,
    s.company_name,
    s.contact_name,
    s.country,
    s.lead_time_days,
    COALESCE(inv.product_count, 0) AS product_count,
    COALESCE(inv.total_stock_units, 0) AS total_stock_units,
    COALESCE(inv.inventory_value, 0.00)::NUMERIC(12, 2) AS inventory_value,
    COALESCE(inv.low_stock_count, 0) AS low_stock_count,
    rev.avg_product_rating
FROM suppliers s
LEFT JOIN (
    SELECT
        supplier_id,
        COUNT(*) AS product_count,
        COALESCE(SUM(stock_quantity), 0) AS total_stock_units,
        COALESCE(SUM(unit_price * stock_quantity), 0.00) AS inventory_value,
        COUNT(*) FILTER (WHERE stock_quantity <= 10) AS low_stock_count
    FROM products
    GROUP BY supplier_id
) inv ON inv.supplier_id = s.supplier_id
LEFT JOIN (
    SELECT
        p.supplier_id,
        ROUND(AVG(r.rating)::NUMERIC, 2) AS avg_product_rating
    FROM products p
    JOIN reviews r ON r.product_id = p.product_id
    WHERE r.is_approved = TRUE
    GROUP BY p.supplier_id
) rev ON rev.supplier_id = s.supplier_id;

-- =========================================================
-- PL/pgSQL Trigger: Automatically keep orders.total_amount
-- synchronized whenever order_items rows change
-- =========================================================

CREATE OR REPLACE FUNCTION fn_sync_order_total_ins()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE orders o
    SET total_amount = COALESCE(
        (SELECT ROUND(SUM(oi.line_total), 2) FROM order_items oi WHERE oi.order_id = o.order_id),
        0.00
    )
    WHERE o.order_id IN (SELECT DISTINCT order_id FROM new_rows);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp;

CREATE OR REPLACE FUNCTION fn_sync_order_total_upd()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE orders o
    SET total_amount = COALESCE(
        (SELECT ROUND(SUM(oi.line_total), 2) FROM order_items oi WHERE oi.order_id = o.order_id),
        0.00
    )
    WHERE o.order_id IN (
        SELECT order_id FROM new_rows
        UNION
        SELECT order_id FROM old_rows
    );
    RETURN NULL;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp;

CREATE OR REPLACE FUNCTION fn_sync_order_total_del()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE orders o
    SET total_amount = COALESCE(
        (SELECT ROUND(SUM(oi.line_total), 2) FROM order_items oi WHERE oi.order_id = o.order_id),
        0.00
    )
    WHERE o.order_id IN (SELECT DISTINCT order_id FROM old_rows);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp;

DROP TRIGGER IF EXISTS trg_order_items_sync_total ON order_items;
DROP TRIGGER IF EXISTS trg_order_items_sync_total_ins ON order_items;
CREATE TRIGGER trg_order_items_sync_total_ins
AFTER INSERT ON order_items
REFERENCING NEW TABLE AS new_rows
FOR EACH STATEMENT
EXECUTE FUNCTION fn_sync_order_total_ins();

DROP TRIGGER IF EXISTS trg_order_items_sync_total_upd ON order_items;
CREATE TRIGGER trg_order_items_sync_total_upd
AFTER UPDATE ON order_items
REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
FOR EACH STATEMENT
EXECUTE FUNCTION fn_sync_order_total_upd();

DROP TRIGGER IF EXISTS trg_order_items_sync_total_del ON order_items;
CREATE TRIGGER trg_order_items_sync_total_del
AFTER DELETE ON order_items
REFERENCING OLD TABLE AS old_rows
FOR EACH STATEMENT
EXECUTE FUNCTION fn_sync_order_total_del();

-- =========================================================
-- PL/pgSQL Trigger: Enforce order status lifecycle & payment caps (A6)
-- =========================================================

CREATE OR REPLACE FUNCTION fn_check_order_status_transition()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.order_status = NEW.order_status THEN
        RETURN NEW;
    END IF;
    IF OLD.order_status IN ('Delivered', 'Cancelled') AND NEW.order_status <> 'Cancelled' THEN
        RAISE EXCEPTION 'Invalid order status transition from % to %', OLD.order_status, NEW.order_status
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.order_status = 'Shipped' AND NEW.order_status IN ('Pending', 'Processing') THEN
        RAISE EXCEPTION 'Invalid order status transition from % to %', OLD.order_status, NEW.order_status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_orders_status_transition ON orders;
CREATE TRIGGER trg_orders_status_transition
BEFORE UPDATE OF order_status ON orders
FOR EACH ROW
EXECUTE FUNCTION fn_check_order_status_transition();

CREATE OR REPLACE FUNCTION fn_check_payment_total()
RETURNS TRIGGER AS $$
DECLARE
    v_order_total NUMERIC(12, 2);
    v_other_paid  NUMERIC(12, 2);
BEGIN
    IF NEW.payment_status NOT IN ('Completed', 'Pending') THEN
        RETURN NEW;
    END IF;
    SELECT total_amount INTO v_order_total FROM orders WHERE order_id = NEW.order_id;
    SELECT COALESCE(SUM(amount), 0.00) INTO v_other_paid
    FROM payments
    WHERE order_id = NEW.order_id
      AND payment_status IN ('Completed', 'Pending')
      AND (TG_OP = 'INSERT' OR payment_id <> NEW.payment_id);
    IF (v_other_paid + NEW.amount) > v_order_total THEN
        RAISE EXCEPTION 'Active payments (%) exceed order total (%)', (v_other_paid + NEW.amount), v_order_total
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_payments_check_total ON payments;
CREATE TRIGGER trg_payments_check_total
BEFORE INSERT OR UPDATE ON payments
FOR EACH ROW
EXECUTE FUNCTION fn_check_payment_total();

-- Case-insensitive unique indexes (A10)
CREATE UNIQUE INDEX IF NOT EXISTS uq_products_stock_code_lower ON products (LOWER(stock_code));
CREATE UNIQUE INDEX IF NOT EXISTS uq_categories_name_lower ON categories (LOWER(category_name));
CREATE UNIQUE INDEX IF NOT EXISTS uq_suppliers_company_lower ON suppliers (LOWER(company_name));
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_lower ON users (LOWER(email));

-- =========================================================
-- PL/pgSQL Trigger: Write one audit_logs entry per changed row,
-- including rows changed by ON DELETE CASCADE or other triggers.
--
-- The trigger argument is the table's primary key column. The
-- application passes its logged-in user in the app.user setting;
-- without one, the database role is recorded.
-- details is JSON: the row for INSERT and DELETE, and
-- {column: {old, new}} of the changed columns for UPDATE.
-- =========================================================

CREATE OR REPLACE FUNCTION fn_audit_log()
RETURNS TRIGGER AS $$
DECLARE
    -- Secrets, binary data, and personal contact fields: only the fact that they changed is logged
    v_hidden  CONSTANT TEXT[] := ARRAY[
        'password_hash', 'image_data',
        'email', 'phone', 'contact_email', 'contact_phone', 'shipping_address'
    ];
    v_old     JSONB;
    v_new     JSONB;
    v_details JSONB;
BEGIN
    IF current_setting('app.skip_audit', true) = 'on' THEN
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        v_old := to_jsonb(OLD);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        v_new := to_jsonb(NEW);
    END IF;

    SELECT jsonb_object_agg(col.key, CASE
        WHEN col.key = ANY (v_hidden) THEN to_jsonb('[hidden]'::TEXT)
        WHEN TG_OP = 'UPDATE' THEN jsonb_build_object('old', v_old -> col.key, 'new', col.value)
        ELSE col.value
    END)
    INTO v_details
    FROM jsonb_each(COALESCE(v_new, v_old)) AS col
    WHERE TG_OP <> 'UPDATE' OR (v_old -> col.key) IS DISTINCT FROM col.value;

    INSERT INTO audit_logs (table_name, operation, record_id, changed_by, details)
    VALUES (
        TG_TABLE_NAME,
        TG_OP,
        (COALESCE(v_new, v_old) ->> TG_ARGV[0])::INTEGER,
        -- session_user: in a SECURITY DEFINER function current_user is the function's owner
        LEFT(COALESCE(NULLIF(current_setting('app.user', true), ''), session_user), 50),
        v_details::TEXT
    );
    RETURN NULL;  -- ignored for AFTER triggers
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp;

DROP TRIGGER IF EXISTS trg_audit_customers ON customers;
CREATE TRIGGER trg_audit_customers
AFTER INSERT OR UPDATE OR DELETE ON customers
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('customer_id');

DROP TRIGGER IF EXISTS trg_audit_orders ON orders;
CREATE TRIGGER trg_audit_orders
AFTER INSERT OR UPDATE OR DELETE ON orders
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('order_id');

DROP TRIGGER IF EXISTS trg_audit_suppliers ON suppliers;
CREATE TRIGGER trg_audit_suppliers
AFTER INSERT OR UPDATE OR DELETE ON suppliers
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('supplier_id');

DROP TRIGGER IF EXISTS trg_audit_categories ON categories;
CREATE TRIGGER trg_audit_categories
AFTER INSERT OR UPDATE OR DELETE ON categories
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('category_id');

DROP TRIGGER IF EXISTS trg_audit_products ON products;
CREATE TRIGGER trg_audit_products
AFTER INSERT OR UPDATE OR DELETE ON products
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('product_id');

DROP TRIGGER IF EXISTS trg_audit_order_items ON order_items;
CREATE TRIGGER trg_audit_order_items
AFTER INSERT OR UPDATE OR DELETE ON order_items
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('item_id');

DROP TRIGGER IF EXISTS trg_audit_shipments ON shipments;
CREATE TRIGGER trg_audit_shipments
AFTER INSERT OR UPDATE OR DELETE ON shipments
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('shipment_id');

DROP TRIGGER IF EXISTS trg_audit_reviews ON reviews;
CREATE TRIGGER trg_audit_reviews
AFTER INSERT OR UPDATE OR DELETE ON reviews
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('review_id');

DROP TRIGGER IF EXISTS trg_audit_payments ON payments;
CREATE TRIGGER trg_audit_payments
AFTER INSERT OR UPDATE OR DELETE ON payments
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('payment_id');

DROP TRIGGER IF EXISTS trg_audit_users ON users;
CREATE TRIGGER trg_audit_users
AFTER INSERT OR UPDATE OR DELETE ON users
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('user_id');

DROP TRIGGER IF EXISTS trg_audit_product_images ON product_images;
CREATE TRIGGER trg_audit_product_images
AFTER INSERT OR UPDATE OR DELETE ON product_images
FOR EACH ROW EXECUTE FUNCTION fn_audit_log('image_id');

-- =========================================================
-- PL/pgSQL Stored Function: Customer Loyalty Tier
-- Classifies a customer into VIP / Gold / Silver / Standard
-- based on total non-cancelled order spend
-- =========================================================

CREATE OR REPLACE FUNCTION fn_customer_tier(p_customer_id INTEGER)
RETURNS VARCHAR(20) AS $$
DECLARE
    v_total NUMERIC(12, 2);
BEGIN
    SELECT COALESCE(SUM(total_amount), 0.00)
    INTO v_total
    FROM orders
    WHERE customer_id = p_customer_id
      AND order_status <> 'Cancelled';

    IF v_total >= 2500.00 THEN
        RETURN 'VIP';
    ELSIF v_total >= 1000.00 THEN
        RETURN 'Gold';
    ELSIF v_total >= 300.00 THEN
        RETURN 'Silver';
    ELSE
        RETURN 'Standard';
    END IF;
END;
$$ LANGUAGE plpgsql STABLE;
