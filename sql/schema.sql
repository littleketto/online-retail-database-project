-- =========================================================
-- Online Retail II - Master DDL (PostgreSQL 16)
-- =========================================================

-- Member 1: customers & orders

CREATE TABLE IF NOT EXISTS customers (
    customer_id        SERIAL PRIMARY KEY,
    first_name         VARCHAR(50)  NOT NULL,
    last_name          VARCHAR(50)  NOT NULL,
    email              VARCHAR(120) NOT NULL UNIQUE,
    phone              VARCHAR(30),
    city               VARCHAR(60),
    country            VARCHAR(60)  NOT NULL,
    registration_date  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS orders (
    order_id          SERIAL PRIMARY KEY,
    customer_id       INTEGER        NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    invoice_no        VARCHAR(20)    NOT NULL UNIQUE,
    order_date        TIMESTAMP      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    order_status      VARCHAR(20)    NOT NULL DEFAULT 'Pending'
                      CHECK (order_status IN ('Pending', 'Processing', 'Shipped', 'Delivered', 'Cancelled')),
    payment_method    VARCHAR(30)    NOT NULL
                      CHECK (payment_method IN ('Credit Card', 'Bank Transfer', 'PayPal')),
    shipping_address  TEXT           NOT NULL,
    total_amount      NUMERIC(10, 2) NOT NULL DEFAULT 0.00
);

-- Member 3: suppliers (required before products, which references it)

CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id     SERIAL PRIMARY KEY,
    company_name    VARCHAR(120) NOT NULL UNIQUE,
    contact_name    VARCHAR(80)  NOT NULL,
    contact_email   VARCHAR(120) NOT NULL UNIQUE,
    contact_phone   VARCHAR(30),
    country         VARCHAR(60)  NOT NULL,
    lead_time_days  INTEGER      NOT NULL DEFAULT 7 CHECK (lead_time_days >= 0)
);

-- Member 2: categories & products

CREATE TABLE IF NOT EXISTS categories (
    category_id    SERIAL PRIMARY KEY,
    category_name  VARCHAR(60)  NOT NULL UNIQUE,
    description    TEXT,
    department     VARCHAR(50)  NOT NULL,
    tax_rate       NUMERIC(4, 2) NOT NULL DEFAULT 0.18,
    display_order  INTEGER      NOT NULL DEFAULT 0,
    is_active      BOOLEAN      NOT NULL DEFAULT TRUE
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
    image_filename  VARCHAR(255)
);

-- Member 4: order_items

CREATE TABLE IF NOT EXISTS order_items (
    item_id        SERIAL PRIMARY KEY,
    order_id       INTEGER        NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    product_id     INTEGER        NOT NULL REFERENCES products(product_id) ON DELETE RESTRICT,
    quantity       INTEGER        NOT NULL CHECK (quantity > 0),
    unit_price     NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    discount_rate  NUMERIC(4, 2)  NOT NULL DEFAULT 0.00,
    line_total     NUMERIC(10, 2) NOT NULL,
    item_notes     TEXT
);

-- Member 3: shipments

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id         SERIAL PRIMARY KEY,
    order_id            INTEGER       NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    carrier_name        VARCHAR(50)   NOT NULL
                        CHECK (carrier_name IN ('DHL', 'FedEx', 'UPS', 'Royal Mail')),
    tracking_number     VARCHAR(50)   NOT NULL UNIQUE,
    shipping_date       DATE          NOT NULL,
    estimated_delivery  DATE,
    shipping_cost       NUMERIC(8, 2) NOT NULL DEFAULT 0.00 CHECK (shipping_cost >= 0),
    shipment_status     VARCHAR(30)   NOT NULL DEFAULT 'Preparing'
                        CHECK (shipment_status IN ('Preparing', 'In Transit', 'Delivered', 'Returned'))
);

-- Member 4: reviews

CREATE TABLE IF NOT EXISTS reviews (
    review_id     SERIAL PRIMARY KEY,
    product_id    INTEGER      NOT NULL REFERENCES products(product_id) ON DELETE CASCADE,
    customer_id   INTEGER      NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
    rating        INTEGER      NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_title  VARCHAR(100) NOT NULL,
    review_text   TEXT         NOT NULL,
    review_date   TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_approved   BOOLEAN      NOT NULL DEFAULT TRUE
);

-- Member 5 (ulue23): payments

CREATE TABLE IF NOT EXISTS payments (
    payment_id      SERIAL PRIMARY KEY,
    order_id        INTEGER        NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    customer_id     INTEGER        NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    transaction_ref VARCHAR(60)    NOT NULL UNIQUE,
    payment_date    TIMESTAMP      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    amount          NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    currency        VARCHAR(10)    NOT NULL DEFAULT 'GBP'
                    CHECK (currency IN ('GBP', 'EUR', 'USD')),
    payment_status  VARCHAR(20)    NOT NULL DEFAULT 'Completed'
                    CHECK (payment_status IN ('Pending', 'Completed', 'Failed', 'Refunded')),
    notes           TEXT
);

-- Extra Table: audit_logs

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id      SERIAL PRIMARY KEY,
    table_name  VARCHAR(50) NOT NULL,
    operation   VARCHAR(10) NOT NULL
                CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    record_id   INTEGER,
    changed_by  VARCHAR(50) DEFAULT 'admin',
    changed_at  TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    details     TEXT
);

-- Extra Table: product_images (PostgreSQL BYTEA BLOB storage for product images)

CREATE TABLE IF NOT EXISTS product_images (
    image_id    SERIAL PRIMARY KEY,
    product_id  INTEGER      NOT NULL UNIQUE REFERENCES products(product_id) ON DELETE CASCADE,
    filename    VARCHAR(255) NOT NULL,
    mime_type   VARCHAR(50)  NOT NULL
                CHECK (mime_type IN ('image/png', 'image/jpeg', 'image/webp')),
    file_size   INTEGER      NOT NULL CHECK (file_size > 0 AND file_size <= 5242880),
    image_data  BYTEA        NOT NULL,
    uploaded_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- =========================================================
-- Indexes for Foreign Keys & Common Query Patterns
-- =========================================================

CREATE INDEX IF NOT EXISTS idx_orders_customer_id      ON orders (customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_order_status     ON orders (order_status);
CREATE INDEX IF NOT EXISTS idx_orders_order_date       ON orders (order_date);

CREATE INDEX IF NOT EXISTS idx_products_category_id    ON products (category_id);
CREATE INDEX IF NOT EXISTS idx_products_supplier_id    ON products (supplier_id);

CREATE INDEX IF NOT EXISTS idx_order_items_order_id    ON order_items (order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_product_id  ON order_items (product_id);

CREATE INDEX IF NOT EXISTS idx_shipments_order_id      ON shipments (order_id);
CREATE INDEX IF NOT EXISTS idx_shipments_status        ON shipments (shipment_status);

CREATE INDEX IF NOT EXISTS idx_reviews_product_id      ON reviews (product_id);
CREATE INDEX IF NOT EXISTS idx_reviews_customer_id     ON reviews (customer_id);

CREATE INDEX IF NOT EXISTS idx_payments_order_id       ON payments (order_id);
CREATE INDEX IF NOT EXISTS idx_payments_customer_id    ON payments (customer_id);
CREATE INDEX IF NOT EXISTS idx_payments_status         ON payments (payment_status);
CREATE INDEX IF NOT EXISTS idx_payments_date           ON payments (payment_date);

CREATE INDEX IF NOT EXISTS idx_audit_logs_table_name   ON audit_logs (table_name);
CREATE INDEX IF NOT EXISTS idx_audit_logs_changed_at   ON audit_logs (changed_at);

CREATE INDEX IF NOT EXISTS idx_product_images_product_id ON product_images (product_id);
