-- Seed data for the e-commerce schema (Day 5). Run AFTER schema.sql, against `ecommerce`.
-- Re-runnable: empties every table first. Deterministic: setseed() makes random() repeat
-- the same sequence, so everyone who runs this gets the same data.
--
-- What's in it (on purpose, so the 25 queries have something to find):
--   8 categories; 66 products (some inactive, some out of stock, 2 in no category,
--     some in two categories, 2 brand new and never sold); 200 users (every 10th has no phone, every 25th has a
--     mixed-case email, 191-200 are soft-deleted, 181-190 never ordered);
--   4,000 orders from May to Nov 2026 (a few heavy buyers, most buy rarely);
--   1-4 items per order (some products sold at an older, lower price before Aug 2026);
--   payments for most orders (succeeded / failed / refunded; some pending orders have none).

BEGIN;

TRUNCATE payments, order_items, orders, product_categories,
         products, categories, addresses, users
    RESTART IDENTITY;          -- also resets the id counters back to 1

SELECT setseed(0.42);

-- ---------- categories (ids 1-8) ----------
INSERT INTO categories (name) VALUES
    ('Electronics'), ('Books'), ('Home & Kitchen'), ('Clothing'),
    ('Sports'), ('Toys'), ('Beauty'), ('Stationery');

-- ---------- users (ids 1-200) ----------
INSERT INTO users (email, password_hash, full_name, phone, created_at, deleted_at)
SELECT
    CASE WHEN g % 25 = 0 THEN 'User' || g || '@Example.com'
         ELSE 'user' || g || '@example.com' END,
    '$argon2id$fake$' || md5(g::text),                      -- not a real hash: seed data only
    (ARRAY['Asha','Ravi','Meera','Arjun','Divya','Kabir','Priya','Rohan','Sneha','Vikram'])[1 + g % 10]
        || ' ' ||
    (ARRAY['Sharma','Iyer','Reddy','Patel','Nair','Gupta','Rao','Khan','Das','Mehta'])[1 + (g / 10) % 10],
    CASE WHEN g % 10 = 0 THEN NULL
         ELSE '98' || lpad(((g * 7919) % 100000000)::text, 8, '0') END,
    timestamptz '2025-01-01 10:00+05:30' + g * interval '1 day',
    CASE WHEN g > 190 THEN timestamptz '2026-11-25 12:00+05:30' END
FROM generate_series(1, 200) AS g
ORDER BY g;

-- ---------- addresses ----------
-- Everyone gets a Home address; every 3rd user also has Work;
-- every 7th user also has an OLD (edited, so soft-deleted) Home address.
CREATE TEMP TABLE seed_cities (n int, city text, state text, pin_prefix text);
INSERT INTO seed_cities VALUES
    (0,'Bengaluru','Karnataka','560'), (1,'Mumbai','Maharashtra','400'),
    (2,'Delhi','Delhi','110'),         (3,'Chennai','Tamil Nadu','600'),
    (4,'Pune','Maharashtra','411'),    (5,'Hyderabad','Telangana','500'),
    (6,'Kolkata','West Bengal','700'), (7,'Jaipur','Rajasthan','302');

INSERT INTO addresses (user_id, label, recipient_name, phone, line1, line2,
                       city, state, pincode, created_at, deleted_at)
SELECT u.id, v.label, u.full_name, coalesce(u.phone, '9000000000'),
       (u.id * 3 + v.k) || ', ' || v.street,
       CASE WHEN u.id % 4 = 0 THEN 'Near City Mall' END,
       c.city, c.state, c.pin_prefix || lpad(((u.id * 37 + v.k) % 1000)::text, 3, '0'),
       u.created_at + v.k * interval '1 hour',
       v.deleted_at
FROM users u
JOIN LATERAL (VALUES
        (1, 'Home', 'MG Road',      NULL::timestamptz, true),
        (2, 'Work', 'Tech Park',    NULL,              u.id % 3 = 0),
        (0, 'Home', 'Old Lane',     u.created_at + interval '30 days', u.id % 7 = 0)
     ) AS v(k, label, street, deleted_at, wanted) ON v.wanted
JOIN seed_cities c ON c.n = (u.id + v.k) % 8
ORDER BY u.id, v.k;

-- ---------- products (ids 1-64) ----------
-- 16 base products x 4 variants. base_cat = the main category.
CREATE TEMP TABLE seed_base (n int, name text, base_cat int);
INSERT INTO seed_base VALUES
    (0,'Wireless Earbuds',1), (1,'Phone Charger',1),  (2,'Mystery Novel',2), (3,'Cookbook',2),
    (4,'Frying Pan',3),       (5,'Water Bottle',3),   (6,'Cotton T-Shirt',4),(7,'Denim Jacket',4),
    (8,'Yoga Mat',5),         (9,'Cricket Bat',5),    (10,'Board Game',6),   (11,'Jigsaw Puzzle',6),
    (12,'Face Wash',7),       (13,'Shampoo',7),       (14,'Notebook',8),     (15,'Gel Pen Set',8);

INSERT INTO products (sku, name, description, price_paise, stock, is_active, created_at)
SELECT
    'SKU-' || lpad(g::text, 4, '0'),
    b.name || ' ' || (ARRAY['Classic','Lite','Pro','Max'])[1 + (g - 1) / 16],
    CASE WHEN g % 3 = 0 THEN '' ELSE 'A ' || lower(b.name) || ' for everyday use.' END,
    (99 + floor(random() * 4900))::bigint * 100,          -- Rs 99 to Rs 4,998, whole rupees
    CASE WHEN g % 12 = 0 THEN 0 ELSE floor(random() * 200)::int END,
    g % 15 <> 0,                                          -- 15, 30, 45, 60 discontinued
    timestamptz '2025-03-01 09:00+05:30' + g * interval '2 days'
FROM generate_series(1, 64) AS g
JOIN seed_base b ON b.n = (g - 1) % 16
ORDER BY g;

-- ---------- product_categories ----------
-- Main category for every product except 31 and 62 (no category at all);
-- every 5th product also gets a second category.
INSERT INTO product_categories (product_id, category_id)
SELECT p.id, b.base_cat
FROM products p
JOIN seed_base b ON b.n = (p.id - 1) % 16
WHERE p.id NOT IN (31, 62);

INSERT INTO product_categories (product_id, category_id)
SELECT p.id, b.base_cat % 8 + 1
FROM products p
JOIN seed_base b ON b.n = (p.id - 1) % 16
WHERE p.id % 5 = 0 AND p.id NOT IN (31, 62);

-- ---------- orders (4,000) ----------
-- Skewed buyers: power(random(), 2) makes low user ids buy far more often.
-- Users 181-190 never order (mapped to 191-200, the soft-deleted ones).
-- total_paise starts as a placeholder (1) and is filled in from the items below.
INSERT INTO orders (user_id, status, total_paise, shipping_address_id, created_at, updated_at)
SELECT s.user_id,
       CASE WHEN s.r < 0.05 THEN 'cancelled'
            WHEN s.r < 0.08 THEN 'pending'
            WHEN s.created_at > timestamptz '2026-11-27 00:00+05:30' THEN 'paid'
            WHEN s.created_at > timestamptz '2026-11-20 00:00+05:30' THEN 'shipped'
            ELSE 'delivered' END,
       1,
       (SELECT a.id FROM addresses a
         WHERE a.user_id = s.user_id
         ORDER BY a.deleted_at IS NOT NULL, a.id  -- active addresses first (false sorts before true)
         LIMIT 1),
       s.created_at,
       s.created_at
FROM (
    SELECT CASE WHEN x > 180 THEN x + 10 ELSE x END AS user_id,
           r,
           created_at
    FROM (
        SELECT 1 + floor(power(random(), 2) * 190)::int AS x,
               random() AS r,
               timestamptz '2026-05-01 00:00+05:30' + random() * interval '212 days' AS created_at
        FROM generate_series(1, 4000)
    ) raw
) s
ORDER BY s.created_at;

-- ---------- order_items (1-4 distinct products per order) ----------
-- Popular products: power(random(), 1.5) favours low product ids.
-- Every 4th product cost 10% less before Aug 2026: unit_price_paise != current price.
INSERT INTO order_items (order_id, product_id, quantity, unit_price_paise)
SELECT o.id,
       p.id,
       1 + floor(power(random(), 3) * 4)::int,
       CASE WHEN o.created_at < timestamptz '2026-08-01 00:00+05:30' AND p.id % 4 = 0
            THEN p.price_paise * 9 / 10
            ELSE p.price_paise END
FROM orders o
CROSS JOIN LATERAL (
    SELECT floor(power(random(), 1.5) * 64)::int + 0 * o.id AS start,   -- "o.id" forces a fresh pick per order
           1 + floor(random() * 4)::int AS n_items
) pick
CROSS JOIN LATERAL generate_series(1, pick.n_items) AS k
JOIN products p ON p.id = 1 + (pick.start + k * 13) % 64;               -- 13 apart: never the same product twice

-- Two new arrivals, added after the last order: never sold (for anti-join queries).
INSERT INTO products (sku, name, description, price_paise, stock, created_at) VALUES
    ('SKU-0065', 'Smart Watch Pro',   'Just arrived.', 699900, 25, timestamptz '2026-11-29 18:00+05:30'),
    ('SKU-0066', 'Fountain Pen Max',  'Just arrived.',  89900, 40, timestamptz '2026-11-29 18:00+05:30');
INSERT INTO product_categories (product_id, category_id) VALUES (65, 1), (66, 8);

-- Fill in the real totals (the deliberate denormalisation).
UPDATE orders o
SET total_paise = t.total
FROM (SELECT order_id, sum(quantity * unit_price_paise) AS total
      FROM order_items GROUP BY order_id) t
WHERE t.order_id = o.id;

-- ---------- payments (at most one per order) ----------
-- Half the pending orders have no payment yet; the other half have a failed one.
-- Cancelled orders were refunded.
INSERT INTO payments (order_id, amount_paise, method, status, created_at, updated_at)
SELECT o.id,
       o.total_paise,
       (ARRAY['upi','card','netbanking','cod'])[1 + floor(power(random(), 1.5) * 4)::int],
       CASE o.status WHEN 'pending'   THEN 'failed'
                     WHEN 'cancelled' THEN 'refunded'
                     ELSE 'succeeded' END,
       o.created_at + interval '2 minutes',
       o.created_at + interval '2 minutes'
FROM orders o
WHERE NOT (o.status = 'pending' AND o.id % 2 = 0)
ORDER BY o.id;

COMMIT;

ANALYZE;   -- refresh the planner's statistics after a bulk load

-- ---------- summary ----------
SELECT 'users' AS table_name, count(*) FROM users
UNION ALL SELECT 'addresses', count(*) FROM addresses
UNION ALL SELECT 'categories', count(*) FROM categories
UNION ALL SELECT 'products', count(*) FROM products
UNION ALL SELECT 'product_categories', count(*) FROM product_categories
UNION ALL SELECT 'orders', count(*) FROM orders
UNION ALL SELECT 'order_items', count(*) FROM order_items
UNION ALL SELECT 'payments', count(*) FROM payments;
