# Week 1 written assessment (Day 6)

**No AI.** No Claude, no ChatGPT, no Copilot or other AI autocomplete, for the whole assessment.
Docs (postgresql.org, docs.python.org), your own notes and your own code are allowed.
Your mentor marks this separately; commit it when you're done.

- Part A (DSA) is **skipped for now**. It will be added after the Day 1–5 DSA work is done.
- Part B: 15 SQL queries. Part C: 10 short concept questions.
- Suggested time: **2 hours** in total. Note your start and end time:
  - Start:
  - End:

**Part B: B1–B6 and B8, B11 done alone; Rest done with Claude's help (hints and review).**

---

## Part B: SQL (15 queries)

**Database:** `ecommerce` (schema in `day-5/e-commerce-schema/schema.sql`, data from `seed.sql`).
Run `SET timezone = 'Asia/Kolkata';` first. Money is in paise; show rupees where a question asks for money.
"Revenue" means `quantity * unit_price_paise` over orders that are **not** cancelled.

For each query: write the SQL, run it, and record the **number of rows** it returned.
If you think a question is ambiguous, write down the interpretation you chose.

**B1.** Active products priced from ₹500 to ₹1,000 **inclusive**, most expensive first. Show SKU, name and price in rupees.
```sql
SELECT sku, name, price_paise/100.0 as price_rupees
FROM products
WHERE is_active and price_paise <=100000 and price_paise >=50000
ORDER BY price_paise DESC;
```
Rows: 13

**B2.** The number of users who signed up in each **month** of 2025, in date order.
```sql
SELECT DATE_TRUNC('month', created_at) as month, count(id) as no_of_users
FROM users
WHERE created_at >= '2025-01-01' AND created_at < '2026-01-01'
GROUP BY DATE_TRUNC('month', created_at)
ORDER BY DATE_TRUNC('month', created_at);
```
Rows:7

**B3.** Orders that contain **exactly 4 different products**. Show the order id, its status and the number of items (total quantity).
```sql
SELECT o.id, o.status, sum(quantity)
FROM orders o
JOIN order_items oi on oi.order_id = o.id
GROUP BY o.id
HAVING count(oi.product_id) = 4;
```
Rows:1021

**B4.** For each payment method: the number of **failed** payments and their total amount in rupees.
```sql
SELECT method, count(*) as failed_payments, sum(amount_paise)/100.0 as amount_rupees
FROM payments
WHERE status = 'failed'
GROUP BY method;
```
Rows:4

**B5.** Orders shipped to **Mumbai** in **November 2026**: order id, customer's full name, order total in rupees, newest first.
```sql
SELECT o.id, u.full_name, o.total_paise/100.0 as total_rupees
FROM orders o
JOIN users u on u.id = o.user_id
JOIN addresses a on a.id = o.shipping_address_id
WHERE a.city = 'Mumbai' and o.created_at >= '2026-11-1'and o.created_at < '2026-11-30'
ORDER BY o.created_at desc;
```
Rows: 66

**B6.** Users who have an **active** Home address and an **active** Work address in **different cities**. Show the user's name and both cities.
*(Addresses are soft-deleted: "active" means not soft-deleted. The address type is in the `label` column.)*
```sql
SELECT u.full_name, a1.city as home_address, a2.city as work_address
FROM users u
JOIN addresses a1 on a1.user_id = u.id and a1.deleted_at is NULL and a1.label = 'Home'
JOIN addresses a2 on a2.user_id = u.id and a2.deleted_at is NULL and a2.label = 'Work'
WHERE a1.city != a2.city;
```
Rows:66 rows

**B7.** Users who placed an order in **September 2026** but **not** in **October 2026**. Show their name and email.
```sql

--september
WITH sept as (SELECT DISTINCT u.id, u.full_name, u.email	
FROM users u 
JOIN orders o on u.id = o.user_id
WHERE o.created_at>='2026-9-1' and o.created_at<'2026-10-1'),
--rows = 167

--october
oct as (SELECT DISTINCT o.user_id
FROM orders o
WHERE o.created_at>='2026-10-1' and o.created_at<'2026-11-1')
--rows = 174

--Final Answer
SELECT sept.full_name, sept.email
FROM sept
LEFT JOIN oct on oct.user_id = sept.id
WHERE oct.user_id IS NULL;



---DONE WITH CLAUDE---
```
Rows:14

**B8.** For each order status: the average number of **units** per order (sum of quantities), rounded to 2 decimal places.
```sql
SELECT status, round(avg(quantity),2)
FROM (
	SELECT o.status, sum(oi.quantity) as quantity
	FROM orders o
	JOIN order_items oi on o.id = oi.order_id
	GROUP BY o.id
)
GROUP BY status;
```
Rows:5

**B9.** Each user's **most recent** order: one row per user who has ordered, with the order id, its date and its total.
```sql
SELECT DISTINCT ON (u.id) u.full_name, o.id as order_id, o.created_at, round(o.total_paise/100.0,2) as total_rupees
FROM users u
JOIN orders o on o.user_id = u.id
ORDER BY u.id, o.created_at DESC, o.id DESC;
---DONE WITH CLAUDE---
```
Rows:190 

**B10.** Users who placed at least one order in **every** month from May to November 2026.
```sql
SELECT u.id, u.full_name
FROM users u
JOIN orders o on o.user_id = u.id
WHERE o.created_at >= '2026-5-1' and o.created_at<'2026-12-1'
GROUP BY u.id
HAVING count(DISTINCT DATE_TRUNC('month', o.created_at)) = 7 ;
---DONE WITH CLAUDE---
```
Rows:94

**B11.** Each category's revenue and its **percentage share** of the sum of all category revenues (all time). Highest share first.
```sql
SELECT c.name, round(sum(oi.quantity * oi.unit_price_paise)/100.0, 2) as revenue_per_category, round(sum(oi.quantity * oi.unit_price_paise)/100.0/(SELECT sum(oi.quantity*oi.unit_price_paise)/100.0
	FROM product_categories pc
	JOIN order_items oi on oi.product_id = pc.product_id
	JOIN orders o on o.id = oi.order_id
	WHERE o.status != 'cancelled')*100, 2) as revenue_percentage
FROM product_categories pc
JOIN categories c on c.id = pc.category_id
JOIN order_items oi on oi.product_id = pc.product_id
JOIN orders o on o.id = oi.order_id
WHERE o.status != 'cancelled'
GROUP BY c.id
ORDER BY sum(oi.quantity * oi.unit_price_paise) desc;

```
Rows:8

**B12.** For every product that sold in either month: its revenue in **September 2026** and in **October 2026**, side by side in two columns (use 0 where it didn't sell).
```sql
SELECT p.name, COALESCE(sum(oi.quantity*oi.unit_price_paise/100.0) FILTER(WHERE o.created_at < '2026-10-1' and o.created_at>='2026-9-1'), 0) as sept_revenue_rupees, COALESCE(sum(oi.quantity*oi.unit_price_paise/100.0) FILTER(WHERE o.created_at < '2026-11-1' and o.created_at>='2026-10-1'), 0) as oct_revenue_rupees
FROM products p
JOIN order_items oi on oi.product_id = p.id
JOIN orders o on o.id = oi.order_id
WHERE  (o.status != 'cancelled') and (o.created_at < '2026-11-1' and o.created_at>='2026-9-1')
GROUP BY p.id;

---DONE WITH CLAUDE---
```
Rows: 64

**B13.** Daily revenue for **November 2026** with a **7-day moving average** (the day itself and the 6 days before it).
```sql
SELECT date_trunc('day', o.created_at)::date as date, round(sum(o.total_paise)/100.0, 2) as daily_revenue, round(avg(sum(o.total_paise)/100.0) OVER (ORDER BY date_trunc('day', o.created_at) ROWS BETWEEN 6 PRECEDING AND CURRENT ROW), 2)  as moving_avg
FROM orders o
WHERE o.created_at < '2026-12-1' and o.created_at >= '2026-11-1' and o.status != 'cancelled'
GROUP BY date_trunc('day', o.created_at)
ORDER BY date_trunc('day', o.created_at);
---DONE WITH CLAUDE---


--For the first 6 days of november the moving average of 7-days is just the days of november. it does not include the days of october.
```
Rows: 28

**B14.** Users who, at least once, went **more than 60 days** between two consecutive orders. Show the user and their longest gap in days.
```sql
WITH gaps as (
	SELECT( o.created_at::date-(LAG(o.created_at) OVER (PARTITION BY o.user_id ORDER BY o.created_at)::date)) as gap, o.user_id
	FROM orders o
)

SELECT u.full_name, max(g.gap) as longest_gap
FROM users u
JOIN gaps g on g.user_id = u.id
GROUP BY u.id
HAVING max(g.gap)>60
ORDER BY longest_gap DESC;


---DONE WITH CLAUDE---

```
Rows:20

**B15.** In **one transaction**: raise the price of every **active Stationery** product by **10%** (rounded to whole paise), show each product's old and new price using `RETURNING`, then **roll back**. Afterwards, show that the prices are unchanged.
```sql
BEGIN ;
UPDATE products
SET price_paise = round(price_paise * 1.1, 0)
WHERE is_active and id IN(
	SELECT p.id
	FROM products p
	JOIN product_categories pc on pc.product_id = p.id
	JOIN categories c on c.id = pc.category_id
	WHERE c.name = 'Stationery'
)
RETURNING sku, old.price_paise as before, new.price_paise as after;

ROLLBACK;

SELECT p.sku, p.price_paise
FROM products p
JOIN product_categories pc on pc.product_id = p.id
JOIN categories c on c.id = pc.category_id
WHERE p.is_active and c.name = 'Stationery'
ORDER BY p.id;

```

---

## Part C: concepts (10 questions)

Answer in your own words, in 2–6 sentences each. A small diagram or code snippet is fine where it helps.

**C1.** How many bytes does UTF-8 use to store the string `"aé😀"`, and why? How can a program reading UTF-8 tell that a byte is **not** the start of a character?
a = 1 byte, é = 2 bytes, 😀 = 4 bytes. total = 7 bytes.

**ANS -** Continuation bytes always start with 10. ascii bytes start with 0 and are 1 byte characters, 110/1110/11110 are the start of first bytes of 2,3,4 byte characters. 


**C2.** You ran `git reset --hard HEAD~2` on your branch by mistake. Your last two commits seem to be gone. How do you get them back, and why is that possible?
**ANS -** git reflog. those commits arent gone, its just that no other commits point at those 2 commits anymore. so they can be retrieved.


**C3.** A module has `total = 0` at the top level. A function inside it runs `total = total + n`. What happens when the function is called, and why? Give two ways to fix it, and say which one you prefer.
**ANS -** it gives an error saying there is no local variable total. the global variable is not accessible to the function unless explicitly specifying `global total`. or just specify a total = 0 at the start of the function. then the function will access the local total and the total in the top level will not be affected.


**C4.** You need the 10 most common IP addresses in a 5 GB log file. Compare reading the whole file into a list with a generator pipeline: memory use, speed, and one limitation of the generator approach.
**ANS -** reading the whole file means storing the file in memory first. this means it takes up 5gb of memory space even though you only need 10 lines of it. It is also slower to load into the memory the first time.
In the generator approach, small parts of the file are fed into the program one at a time. this means there is no loading time. The limitation is that the file cannot be reaccessed again without creating another generator. in the first case, the file is loaded into memory and can be reaccessed any time very quickly.

**C5.** Your benchmark hashed files with threads and with processes. Explain why threads can speed up hashing despite the GIL, and describe a situation where a process pool would end up **slower** than running sequentially.
**ANS -** hashing is a process which uses C code. GIL only prevents python bytecode to use multiple threads at a time, but since hashing is not a python bytecode instruction, it utilizes multiple threads and thus threading speeds up hashing. 
if the time for the process to complete is lesser than that to load it onto memory, then creating multiple processes means loading time is increased much more than the processing time is decreased. in that case its best to run sequentially.


**C6.** A FastAPI endpoint is declared `async def` and calls `time.sleep(2)` inside it. Ten clients call it at the same moment. Roughly how long does the last client wait, and why? Give two different fixes.
**ANS -** The last client waits for 20 secs. this is because time.sleep(2) block the whole process loop. we must use something like await asyncio.sleep(2). the await here signifies that the thread can be freed for other tasks.

**C7.** A client sends `POST /payments` with an idempotency key. The network times out and the client retries with the **same key**, but the amount was changed by a bug from ₹500 to ₹900. What should the server do, and how does it detect this case?
**ANS -** The server should check if the idempotency key is the same. If its not the same then there is no doubt and the post request should be executed again. But if it is the same then, it should just be ignored even though the body is now different. and send back the original request made. this case can be detected by cross checking with the previous request.

**C8.** A teammate says: "CORS must be broken: the request works with curl but fails in the browser." Explain what CORS is for, who enforces it, whom it protects, and what the actual fix is.
**ANS -**CORS is a rule enforced by modern browsers where it does not allow requests coming from a different host than origin. this is to prevent two open tabs from interfering and being able to read each other's data. it protects the user by restricting other tabs from sending cross origin requests. we need to allow the particular origin from where the request should be permittted on the server side code.

**C9.** A table `orders(order_id PK, customer_id, customer_email, product_ids)` stores `product_ids` as a comma-separated string. Name each normal-form problem in this design and give the corrected tables.
**ANS -** It violates the "one value per field" rule in 'product_ids'. 'customer_email' depends on 'customer_id'(another non-key column).  
orders(order_id PK, customer_id, customer_email) order_products(order_id, product_id    PK = (order_id, product_id))

**C10.** There's an index on `orders (customer_id, created_at)`. For each query, say whether the index can be used well, and why:
- (a) `WHERE customer_id = 42 ORDER BY created_at DESC LIMIT 10`
- (b) `WHERE created_at > now() - interval '1 day'`
- (c) `WHERE customer_id = 7`, where customer 7 has placed 60% of all orders
(a) yes because the index first sorts by customer_id then created_at
(b) no
(c) yes

Then explain how you would **find out** which plan Postgres actually chose.
**ANS -** i would use the EXPLAIN ANALYSE clause. EXPLAIN just tells the plan. ANALYZE executes the query and gives the results with timings taken by each step.