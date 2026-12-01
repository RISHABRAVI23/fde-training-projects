# 25 SQL queries (Day 5)

Database: `ecommerce`, loaded with `schema.sql` + `seed.sql`.

## Before you start
- **Time zone:** the container's session time zone is UTC. Run this first in every session so "a day" and "a month" mean Indian days and months:
  ```sql
  SET timezone = 'Asia/Kolkata';
  ```
- **"Today"** is 2026-11-30, so **"last month" = October 2026**.
- **Money:** columns are paise. Show rupees with `price_paise / 100.0` (the `.0` avoids integer division).
- **Revenue** means `quantity * unit_price_paise` from `order_items` (the price **paid**), for orders whose status is **not** `cancelled`, unless a question says otherwise.
- Write each answer in the SQL block under its question. Before you run it, write down roughly how many rows you expect.

---

## A. Filtering and sorting

**1.** All **active** products, cheapest first. Show `sku`, `name` and the price in rupees.
```sql
SELECT sku, name, price_paise/100.0 as price
FROM products
WHERE is_active
ORDER BY price;
```

**2.** Products that are **active but out of stock**.
```sql
SELECT sku, name, price_paise/100.0 as price
FROM products 
WHERE is_active AND stock = 0;
```

**3.** **Active** (not soft-deleted) users who have **no phone number**.
```sql
SELECT id, email, full_name
FROM users 
WHERE deleted_at IS NULL AND phone IS NULL;
```

**4.** Users whose email contains **uppercase** letters. (Hint: compare the email with `lower(email)`.)
```sql
SELECT id, email, full_name
FROM users 
WHERE email != lower(email);
```

**5.** Orders placed on **15 November 2026**, newest first. (Careful: `created_at` is a timestamp, not a date.)
```sql
SELECT id, total_paise/100.0 as total_rupees, user_id, created_at
FROM orders 
WHERE created_at >= '2026-11-15' AND created_at < '2026-11-16'
ORDER BY created_at desc;
```

---

## B. Aggregates, GROUP BY, HAVING

**6.** The number of orders in each **status**.
```sql
SELECT status, count(status) as count
FROM orders
GROUP BY status;
```

**7.** Revenue (in rupees) **per month**, oldest month first. (Hint: `date_trunc('month', ...)`.)
```sql
SELECT date_trunc('month', created_at) as month, sum(total_paise)/100 as monthly_revenue
FROM orders
WHERE status != 'cancelled'
GROUP BY date_trunc('month', created_at)
ORDER BY date_trunc('month', created_at);
```

**8.** The **average order total** (in rupees) for each **payment method**, counting only succeeded payments.
```sql
SELECT p.method as method, avg(o.total_paise)/100 as avg_order_total
FROM payments p
JOIN orders o ON o.id = p.order_id
WHERE p.status = 'succeeded'
GROUP BY p.method;

```

**9.** Users with **more than 20 orders**: name, email, order count, most orders first.
```sql
SELECT u.full_name, u.email, count(*) AS order_count
FROM users u
JOIN orders o ON o.user_id = u.id
GROUP BY u.id
HAVING count(*) > 20
ORDER BY order_count desc, u.full_name;
```

---

## C. Joins

**10.** The 20 most recent orders, with the customer's **full name** and the **city** they were shipped to.
```sql
SELECT o.id, u.full_name, a.city
FROM orders o
JOIN users u ON o.user_id = u.id
JOIN addresses a ON o.shipping_address_id = a.id
ORDER BY o.created_at desc, o.id desc
LIMIT 20;
```

**11.** Every product with its category name: one row per product–category pair. Products with **no category** must still appear (with NULL).
```sql
SELECT p.sku, p.name as Product_Name, c.name as Category_Name
FROM products p
LEFT JOIN product_categories pc ON p.id = pc.product_id
LEFT JOIN categories c ON c.id = pc.category_id
ORDER BY p.sku;
```

**12.** Users who have **never placed an order**. (An anti-join: two ways to write it. Pick one, then try the other.)
```sql
---V1
SELECT u.id, u.full_name
FROM users u
LEFT JOIN orders o ON o.user_id = u.id
WHERE o.user_id IS NULL
ORDER BY ;


---V2
SELECT u.id, u.full_name
FROM users u
WHERE NOT EXISTS (
  SELECT 1
  FROM orders o
  WHERE o.user_id = u.id
)
ORDER BY u.id;
```

**13.** Products that have **never been sold**.
```sql
SELECT p.sku, p.name, oi.product_id
FROM products p
LEFT JOIN order_items oi ON oi.product_id = p.id
WHERE oi.product_id IS NULL;
```

**14.** Products that were sold at least once at a price **different** from their current price. Show the current price and the lowest price ever paid.
```sql
SELECT p.sku, p.name, p.price_paise/100.0 AS current_price, min(oi.unit_price_paise)/100.0 AS min_price
FROM products p
JOIN order_items oi ON oi.product_id = p.id
WHERE oi.unit_price_paise != p.price_paise
GROUP BY p.id;
```

---

## D. Subqueries and set operations

**15.** Orders whose total is **above the average** order total.
```sql
SELECT id, total_paise/100.0 AS total_rupees
FROM orders
WHERE total_paise > (SELECT avg(total_paise) FROM orders);
```

**16.** Users who have bought from **both** Electronics **and** Books (in any orders). Show name and email.
```sql
WITH oc_junc AS 
(SELECT u.id AS user_id, u.full_name, u.email, c.name AS category
FROM categories c
JOIN product_categories pc ON pc.category_id = c.id
JOIN products p ON p.id = pc.product_id
JOIN order_items oi ON oi.product_id = p.id
JOIN orders o ON o.id = oi.order_id
JOIN users u ON u.id = o.user_id
)
SELECT u1.full_name, u1.email
FROM (SELECT DISTINCT user_id, full_name, email FROM oc_junc WHERE category = 'Electronics') u1
JOIN (SELECT DISTINCT user_id FROM oc_junc WHERE category = 'Books') u2 ON u1.user_id = u2.user_id;

```

**17.** One combined list of **every phone number** we have, from both `users` and `addresses`, with **no duplicates** and no NULLs.
```sql
(SELECT u.phone FROM users u WHERE u.phone IS NOT NULL
UNION
SELECT a.phone FROM addresses a);
```

---

## E. CTEs

**18.** Using a CTE: each user's **lifetime spend** on **delivered** orders, then the **top 10** spenders with their names.
```sql
WITH uo AS (
  SELECT u.full_name, u.id, sum(o.total_paise)/100.0 as total_rupees
  FROM users u
  JOIN orders o ON o.user_id = u.id
  WHERE o.status = 'delivered'
  GROUP BY u.id
)
SELECT full_name, total_rupees
FROM uo
ORDER BY total_rupees DESC
LIMIT 10;
```

**19.** For **October 2026**: each category with the number of **distinct products** sold in it and its revenue, highest revenue first.
```sql

SELECT c.name as category, count(DISTINCT p.id) as distinct_products, sum(oi.quantity*oi.unit_price_paise)/100.0 as revenue
FROM product_categories pc
JOIN categories c ON c.id = pc.category_id
JOIN products p ON p.id = pc.product_id
JOIN order_items oi on oi.product_id = p.id
JOIN orders o on o.id = oi.order_id
WHERE o.status != 'cancelled' AND DATE_TRUNC('month', o.created_at)>='2026-10-01' AND DATE_TRUNC('month', o.created_at) <'2026-10-31'
GROUP BY c.id
ORDER BY revenue DESC;

```

---

## F. Window functions

**20.** All of **user 5**'s orders, numbered 1, 2, 3, ... in date order (`ROW_NUMBER`), with each order's total.
```sql
SELECT ROW_NUMBER() OVER (ORDER BY o.created_at, o.id) AS order_no, o.id AS order_id, o.created_at, o.total_paise / 100.0 AS total_rupees
FROM orders o
WHERE o.user_id = 5
ORDER BY order_no;
```

**21.** For each user who has ordered: their signup date, their **first** order date, and the **number of days** between them.
```sql
WITH firsts AS (
    SELECT u.id, u.full_name, u.created_at AS signed_up, min(o.created_at) AS first_order
    FROM users u
    JOIN orders o ON o.user_id = u.id
    GROUP BY u.id
)
SELECT id, full_name, signed_up::date, first_order::date,
       first_order::date - signed_up::date AS days_to_first_order
FROM firsts
ORDER BY id;
```

**22.** Daily revenue for **October 2026**, with a **running total** across the month.
```sql
WITH daily AS (
    SELECT o.created_at::date AS day,
           sum(oi.quantity * oi.unit_price_paise) / 100.0 AS revenue
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.id
    WHERE o.status <> 'cancelled'
      AND o.created_at >= '2026-10-01 00:00+05:30'
      AND o.created_at <  '2026-11-01 00:00+05:30'
    GROUP BY day
)
SELECT day, revenue, sum(revenue) OVER (ORDER BY day) AS running_total
FROM daily
ORDER BY day;
```

**23.** Revenue per month, with the **change from the previous month** in rupees and as a percentage (`LAG`).
```sql
WITH monthly AS (
    SELECT date_trunc('month', o.created_at)::date AS month,
           sum(oi.quantity * oi.unit_price_paise) / 100.0 AS revenue
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.id
    WHERE o.status <> 'cancelled'
    GROUP BY month
)
SELECT month, revenue,
       revenue - LAG(revenue) OVER (ORDER BY month) AS change_rupees,
       round((revenue - LAG(revenue) OVER (ORDER BY month)) * 100.0
             / LAG(revenue) OVER (ORDER BY month), 1) AS change_pct
FROM monthly
ORDER BY month;
```

**24.** ⭐ **Top 3 products per category by revenue last month (October 2026).** Show the category, product, revenue and rank.
Before writing it, decide: if two products tie for 3rd place, should both appear? Which of `ROW_NUMBER`, `RANK`, `DENSE_RANK` gives the behaviour you chose?
```sql
WITH product_revenue AS (
    SELECT c.name AS category, p.name AS product,
           sum(oi.quantity * oi.unit_price_paise) / 100.0 AS revenue
    FROM categories c
    JOIN product_categories pc ON pc.category_id = c.id
    JOIN products p            ON p.id = pc.product_id
    JOIN order_items oi        ON oi.product_id = p.id
    JOIN orders o              ON o.id = oi.order_id
    WHERE o.status <> 'cancelled'
      AND o.created_at >= '2026-10-01 00:00+05:30'
      AND o.created_at <  '2026-11-01 00:00+05:30'
    GROUP BY c.id, p.id
),
ranked AS (
    SELECT category, product, revenue,
           RANK() OVER (PARTITION BY category ORDER BY revenue DESC) AS rnk
    FROM product_revenue
)
SELECT category, rnk, product, revenue
FROM ranked
WHERE rnk <= 3
ORDER BY category, rnk, product;
```

---

## G. Writes and transactions

**25.** **Place an order** as one transaction, then **undo it**: user 7 buys 2 × product 3.
Inside `BEGIN; ... ROLLBACK;`:
1. reduce product 3's stock by 2, **only if there's enough** (one conditional `UPDATE`; check the row count it reports);
2. insert the order (use `RETURNING id`), with the correct `total_paise` and one of user 7's **active** addresses;
3. insert the order item at the **current** price;
4. `SELECT` the new order to check it;
5. `ROLLBACK`, then show that the order is gone and the stock is back to what it was.
```sql

```

---

## When you're done
Say **"review this"** and I'll check each query for correctness, NULL traps, join multiplication and readability.
