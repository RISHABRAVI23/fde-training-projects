-- E-commerce schema (Day 5). Built from schema.md.
-- Run against the `ecommerce` database (not `shop`: that one holds the lesson tables).
-- Re-runnable: drops everything first. ⚠️ That also deletes all data in these tables.

DROP TABLE IF EXISTS payments, order_items, orders, product_categories,
                     products, categories, addresses, users;

-- ---------- users ----------
CREATE TABLE users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         TEXT        NOT NULL,
    password_hash TEXT        NOT NULL,
    full_name     TEXT        NOT NULL,
    phone         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at    TIMESTAMPTZ DEFAULT NULL,

    CONSTRAINT users_full_name_length CHECK (length(full_name) BETWEEN 1 AND 100)
);

-- Unique email, case-insensitive, among active (not soft-deleted) users only.
CREATE UNIQUE INDEX users_email_active_unique
    ON users (lower(email))
    WHERE deleted_at IS NULL;

-- ---------- addresses (immutable: an edit inserts a new row) ----------
CREATE TABLE addresses (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id        BIGINT      NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    label          TEXT,
    recipient_name TEXT        NOT NULL,
    phone          TEXT        NOT NULL,
    line1          TEXT        NOT NULL,
    line2          TEXT,
    city           TEXT        NOT NULL,
    state          TEXT        NOT NULL,
    pincode        TEXT        NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at     TIMESTAMPTZ,

    CONSTRAINT addresses_pincode_format CHECK (pincode ~ '^[0-9]{6}$')
);

CREATE INDEX addresses_user_active_idx
    ON addresses (user_id)
    WHERE deleted_at IS NULL;

-- ---------- categories ----------
CREATE TABLE categories (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       TEXT        NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT categories_name_length CHECK (length(name) BETWEEN 1 AND 50)
);

-- ---------- products ----------
CREATE TABLE products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku         TEXT        NOT NULL UNIQUE,
    name        TEXT        NOT NULL,
    description TEXT        NOT NULL DEFAULT '',
    price_paise BIGINT      NOT NULL,
    stock       INT         NOT NULL DEFAULT 0,
    is_active   BOOLEAN     NOT NULL DEFAULT true,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT products_name_length    CHECK (length(name) BETWEEN 1 AND 200),
    CONSTRAINT products_price_positive CHECK (price_paise > 0),
    CONSTRAINT products_stock_non_negative CHECK (stock >= 0)
);

-- ---------- product_categories (junction) ----------
CREATE TABLE product_categories (
    product_id  BIGINT NOT NULL REFERENCES products (id)   ON DELETE CASCADE,
    category_id BIGINT NOT NULL REFERENCES categories (id) ON DELETE CASCADE,

    PRIMARY KEY (product_id, category_id)
);

-- The PK starts with product_id; this serves "products in category X".
CREATE INDEX product_categories_category_idx ON product_categories (category_id);

-- ---------- orders ----------
CREATE TABLE orders (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id             BIGINT      NOT NULL REFERENCES users (id)     ON DELETE RESTRICT,
    status              TEXT        NOT NULL DEFAULT 'pending',
    total_paise         BIGINT      NOT NULL,  -- denormalised copy of SUM(quantity * unit_price_paise)
    shipping_address_id BIGINT      NOT NULL REFERENCES addresses (id) ON DELETE RESTRICT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT orders_status_valid CHECK (
        status IN ('pending', 'paid', 'shipped', 'delivered', 'cancelled')
    ),
    CONSTRAINT orders_total_positive CHECK (total_paise > 0)
);

CREATE INDEX orders_user_created_idx ON orders (user_id, created_at);
CREATE INDEX orders_created_idx      ON orders (created_at);

-- ---------- order_items ----------
CREATE TABLE order_items (
    order_id         BIGINT NOT NULL REFERENCES orders (id)   ON DELETE RESTRICT,
    product_id       BIGINT NOT NULL REFERENCES products (id) ON DELETE RESTRICT,
    quantity         INT    NOT NULL,
    unit_price_paise BIGINT NOT NULL,  -- the price at purchase, not the current price

    PRIMARY KEY (order_id, product_id),
    CONSTRAINT order_items_quantity_positive   CHECK (quantity > 0),
    CONSTRAINT order_items_unit_price_positive CHECK (unit_price_paise > 0)
);

CREATE INDEX order_items_product_idx ON order_items (product_id);

-- ---------- payments (one per order) ----------
CREATE TABLE payments (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id     BIGINT      NOT NULL UNIQUE REFERENCES orders (id) ON DELETE RESTRICT,
    amount_paise BIGINT      NOT NULL,
    method       TEXT        NOT NULL,
    status       TEXT        NOT NULL DEFAULT 'pending',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT payments_amount_positive CHECK (amount_paise > 0),
    CONSTRAINT payments_method_valid CHECK (method IN ('card', 'upi', 'netbanking', 'cod')),
    CONSTRAINT payments_status_valid CHECK (
        status IN ('pending', 'succeeded', 'failed', 'refunded')
    )
);
