# Week 2 written assessment (Day 6)

**No AI.** No Claude, no ChatGPT, no Copilot or other AI autocomplete, for the whole assessment.
Docs (postgresql.org, docs.python.org, mongodb.com/docs), your own notes and your own code are allowed.
Your mentor marks this separately; commit it when you're done.

- Part A: 3 DSA problems. Part B: 10 data questions. Part C: 12 short concept questions.
- Suggested time: **3 hours** in total. Note your start and end time:
  - Start:
  - End:
- If you can't answer something, write **"don't know"** or **"not studied"**. A blank and a guess both hide the gap.

---

## Part A: DSA

Write each solution in its own file next to this one (`a1.py`, `a2.py`, `a3.py`), with a few test
cases of your own. Under each, state the time and space complexity. Targets: easy 15 minutes,
medium 35 minutes. Write down how long each one took.

Trees use this node:

```python
class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val
        self.left = left
        self.right = right
```

**A1 (easy, trees).** Given the root of a binary tree, return `True` if the tree is a mirror image of
itself around its centre.

```
    1                1
   / \              / \
  2   2            2   2
 / \ / \            \   \
3  4 4  3            3   3
   True               False
```

Time taken: · Complexity:

**A2 (easy, intervals).** You are given meetings as `[start, end]` pairs. Return `True` if one person
can attend all of them. A meeting that starts exactly when another ends does not clash.
`[[0,30],[5,10],[15,20]]` → `False` · `[[7,10],[2,4]]` → `True` · `[[1,5],[5,8]]` → `True`

Time taken: · Complexity:

**A3 (medium, heaps).** Given a list of words and an integer `k`, return the `k` most frequent words,
most frequent first. Words with the same frequency are ordered alphabetically.
`["b","a","c","a","b","d"], k=3` → `["a","b","c"]`

Aim for better than sorting every distinct word.

Time taken: · Complexity:

---

## Part B: data (10 questions)

### Transactions and locking

Answer these from memory first. You may then check them in two `psql` sessions; if the result
differs from your answer, keep both and say what you got wrong.

**B1.** `products.stock` is 5. Two sessions under Read Committed each run: `SELECT stock` into the
application, subtract 2 in Python, `UPDATE products SET stock = <result>`, `COMMIT`. Both read before
either writes. What is the final stock, and what is this anomaly called? Give **two** different fixes
(one pessimistic, one that needs no explicit lock) and say what the second session experiences in each.

Answer:final stock = 3. update lost
run it under repeatable read isolation (optimistic). Here the second session will be aborted and a retry would have to be handled from the backend.

we can make the first session lock the row when its working(pessimistic). then the second session will be frozen until the 1st finishes then it will look for the row again and update on the new value

**B2.** The rule is "at least one of products 1 and 2 must stay active". Both are active. Two admins,
in two Repeatable Read transactions, each check that the _other_ product is active and then
deactivate their own. What is the end state? What is this anomaly called? How would Serializable
behave, and what must the application then do? Give one fix that works without Serializable.

Answer: this is a write skew type of anomaly which is not prevented by repeatable read isolation level. so it will work without any errors but the behaviour is wrong as both the products with become inactive. Serializable isolation level does not allow the second transaction run if it is looking at a dependency that has been changed now. now the app must retry the second request/transaction.

Fix:

**B3.** A table `jobs (id, status, run_at, started_at)`. Write **one** statement that claims the oldest
due `pending` job, marks it `running` and returns it, so that two workers never get the same job and
neither waits for the other.

```sql
UPDATE jobs
SET status = 'running', started_at = now()
WHERE id = (
  SELECT id FROM jobs WHERE status = 'pending' AND (started_at IS NULL) AND (run_at <= now()) ORDER BY run_at LIMIT 1 FOR UPDATE SKIP LOCKED
  )
RETURNING *;
```

**B4.** Session 1 updates product 1, then product 2. Session 2 updates product 2, then product 1.
Both are inside transactions and interleave. Describe exactly what Postgres does, what each session
sees, and how you would change the code so it can't happen.

Answer: postgres runs session 1 which locks product 1 row and session 2 locks product 2 row. both look for the other row which leads to a deadlock. postgres detects it after sometime and terminates one transaction.
run the updates in the same order. always product 1 then product 2.

### SQL

Database: your Week 1 `ecommerce`. Run `SET timezone = 'Asia/Kolkata';` first. "Revenue" means
`quantity * unit_price_paise` over orders that are not cancelled. Show money in rupees.
Record the number of rows each query returns.

**B5.** For November 2026: revenue per category, and each category's percentage of the total of those
category figures. Highest first. (A product can be in more than one category.)

```sql
WITH total_rev AS (
    SELECT sum(total_paise) as total
    FROM orders o
    WHERE o.created_at <'2026-12-1' AND o.created_at >='2026-11-1' AND o.status != 'cancelled'
)
SELECT c.name as category_name, sum(oi.quantity * oi.unit_price_paise)/100.0 as rev_per_category, sum(oi.quantity * oi.unit_price_paise)/(SELECT total from total_rev) * 100.0 as percent_rev_per_category
FROM order_items oi
JOIN product_categories pc ON pc.product_id = oi.product_id
JOIN categories c ON pc.category_id = c.id
JOIN orders o ON o.id = oi.order_id
WHERE o.created_at <'2026-12-1' AND o.created_at >='2026-11-1' AND o.status != 'cancelled'
GROUP BY c.name
ORDER BY rev_per_category desc;


```

Rows: 8

**B6.** For every user with at least two orders: their user id, the time of their latest order, and the
gap between it and the order before it. Longest gap first.

```sql
WITH prev_table as (SELECT o.user_id, o.created_at, LAG(o.created_at) OVER (PARTITION BY o.user_id ORDER BY o.created_at) as previous_order_at
  FROM orders o WHERE o.status != 'cancelled'
),
latest as (SELECT DISTINCT ON (user_id) user_id, created_at, previous_order_at, created_at - previous_order_at as gap
FROM prev_table
ORDER BY user_id, created_at desc)

SELECT user_id, created_at, gap
FROM latest
WHERE gap IS NOT NULL
ORDER BY gap desc;
```

Rows: 190

**B7.** This query runs every minute on a large `orders` table:

```sql
SELECT id, user_id, created_at FROM orders
WHERE status = 'pending' AND created_at < now() - interval '1 day'
ORDER BY created_at LIMIT 100;
```

Write the best index for it and say why. How do you create it without blocking writes, and how do you
prove it is used?

Answer:
We can index the created_at column since it is being queried on the most. you can create it without blocking writes using CREATE INDEX CONCURRENTLY.

```sql

```

### Aggregation pipelines

Write these even if you have no MongoDB running (say whether you ran them). Collections:

```js
// orders
{ _id: 101, user_id: 7, status: "delivered", created_at: ISODate("2026-11-04T09:00:00Z"),
  items: [ { product_id: 3, name: "Notebook", category: "Stationery",
             quantity: 2, unit_price_paise: 12000 } ] }
// users
{ _id: 7, full_name: "Asha Rao", email: "asha@example.com" }
```

**B8.** Revenue per category in rupees for November 2026 (UTC), excluding cancelled orders, highest first.

```js
db.orders.aggregate([
  {$match: {status: {$ne: 'cancelled'}, created_at: {
    $gte:ISODate("2026-11-01T00:00:00Z"),
    $lt:ISODate("2026-12-01T00:00:00Z")
  }}}, 
  {$unwind: "$items"},
  {$group: {
    _id: "$items.category",
    rev_per_category: {$sum: {$multiply: ["$items.quantity", "$items.unit_price_paise"]}}
  }}, 
  {$sort: {rev_per_category: -1, _id: 1}}, 
  { $project: {  
    _id: 0,
    category: "$_id",
    rev_per_category: {$round: [{$divide: ["$rev_per_category", 100.0]}, 2]},
} }
])
```

**B9.** The 5 users with the highest total spend among users with more than 3 non-cancelled orders.
Show user id, order count and total.

```js
db.orders.aggregate([
  {$match: {status: {$ne: "cancelled"}}},
  {$unwind: "$items"},
  {$group:{
    _id: "$_id",
    user_id: {$first: "$user_id"},
    order_total: {$sum: {$multiply: ["$items.quantity", "$items.unit_price_paise"]}}
  }},
  {$group: {
    _id: "$user_id",
    user_id: {$first: "$user_id"},
    total: {$sum: "$order_total"},
    order_count: {$sum: 1}
  }},
  {$match: {order_count:{$gt: 3}}},
  {$sort: {total: -1, _id: 1}},
  {$limit: 5},
  {$project: {
    _id: 0, 
    user_id: "$_id", 
    order_count: 1, 
    total: {$round: [{$divide: ["$total", 100.0]}, 2]}
  }}
])
```

**B10.** The 10 largest non-cancelled orders by value, each with the customer's name. Then say in one
or two sentences whether this would be simpler in SQL, and why.

```js
db.orders.aggregate([
  {$match: {status: {$ne: "cancelled"}}},
  {$unwind: "$items"},
  {$group:{
    _id: "$_id",
    user_id: {$first: "$user_id"},
    order_total: {$sum: {$multiply: ["$items.quantity", "$items.unit_price_paise"]}}
  }},
  {$sort: {order_total: -1, _id:1}},
  {$limit: 10},
  {$lookup:{
    from:"users",
    localField:"user_id",
    foreignField:"_id",
    as: "user"
  }},
  {$unwind: "$user"},
  {$project:{
    _id: 0,
    order_id: "$_id",
    user_id: 1, 
    order_total: {$round: [{$divide: ["$order_total", 100.0]}, 2]}, 
    customer_name: "$user.full_name"
  }}
])
```
in SQL the table itself would have a different format and we would have to join tables orders, order_items and users. it would be a bit simpler because we wouldnt have to unwind the list and group it back again. we can just join them and group once.

---

## Part C: concepts (short answers, in your own words)

**C1.** What is the difference between authentication and authorisation? Give one bug of each kind in a notes app.
Authentication is checking if a user and his credentials are correct to log in. Authorisation is checking whether the user has the permission to access the content that is requested.
Authentication bug: logging in with a wrong username or password is an authentication error.
Authorisation error: trying to access another user's note.


**C2.** A server receives a JWT. List everything it must check before trusting it, and name the attack
that works if the algorithm is not pinned.
it should check that the jwt was meant for it. check if the signature matches the message. 

**C3.** How does refresh token rotation with reuse detection catch a stolen token? Who gets logged out?
when a refresh token is used by anyone, the server gives back a new refresh token and marks the previous token as used. so now if the attacker or the user uses the previous refresh token to login or get an access token then the server flags it and revokes all the refresh tokens of the family. this logs the user and the attacker out immediately.

**C4.** In the authorization code flow with PKCE, what do `state` and the code verifier each protect against?
PKCE is a key used to check that the server that started the login is the one who finishes it. the server creates a code verifier and sends the hash through the browser to the provider which keeps the hash with itself and sends back the code through url to the app which then directly connects with the provider to share the code and the verifier to verify that it is the one that asked for the tokens.

State is a code that is made by the app and sent to save the browser session while redirecting the browser to the provider. it checks the state when it gets back the code and rejects the code if state is changed or missing. It protects against CSRF.

**C5.** Why are passwords hashed with Argon2id, while a random refresh token can be stored as SHA-256?
It is a hashing algorithm that takes a bit longer to hash and adds salt in the hash which makes the hashes different for same passwords also. this is to protect against brute force attacks on the passwords. but since refresh tokens only need to be verified whether they were changed or not, we can use the hashing algorithm like SHA0256. 

**C6.** Describe cache-aside for reading one note. What should the cache key contain, and where is the
permission check, so one user never gets another's private note?
When reading one note for the first time we get it from the db and store it in redis with a short expiry time. Each time the same request comes in again, we get the permission information from the db(in order to get the most updated info) and return the note from the redis while also refreshing the expiry timer of the note stored in redis. This is cache-aside.

**C7.** A request reads a note from the database just before another request updates it and
invalidates the cache. How can stale data end up cached, and how can you limit or prevent it?
Since cached data has an expiry and persists in the redis until it is manually deleted or expires, if we update the db before the cached data has expired, the data in the cache becomes invalid until it expires. We can limit it by redusing the expiry timer on the cache but it can be prevented by deleting that note from the cache whenever the database row of that note is updated.

**C8.** Your Redis-backed rate limiter can't reach Redis. Fail open or fail closed: what would you pick
for login and for ordinary reads, and why?
Fail closed for login since it is sensitive and may get bombarded/attacked with requests. This prevents password guessing.
Fail open for ordinary reads. Here failing closed would mean the full app goes down. Since the auth systems still work we can keep the requests coming. 

**C9.** What does at-least-once delivery mean? Show how an export job stays correct if it runs twice.
It means that a job in a job list must not be marked done until the worker returns and marks it itself after finishing the work. if the worker crashes after completing the work but before the job is marked done, then the job is sent to the worker again which means it will deliver atleast once. Thus we should have idempotent jobs.

**C10.** What problem does the transactional outbox solve? What can still happen twice?
Transactional outbox stores jobs that take time require requests to be sent to two different services (db and a service provider / broker) which cant be bound in a transaction. so it saves the data in the database and puts the job in the outbox from where a worker keeps pulling jobs to do until they are marked done. they are only marked done when a worker returns and marks it itself. so a server could crash after a job is done but before it is marked so when retrying it might come back and do the job again. 

**C11.** What does a multi-stage Dockerfile buy you? Why copy the requirements file before the source code,
and why not run as root?
Multi-stage building prevents redundant commands from being run when not required. One stage does all the building and dependency installing whereas the final stage only copies in the files needed to run the program. images become smaller and faster to pull.

**C12.** Your deploy script rolls back to the previous image after a failed health check, but the
migration has already run. What rule must migrations follow for this to be safe? Give an example
of renaming a column that way.
migrations must rollout in stages. they should introduce the new fields without directly putting the previous obsolete fields out of use. then it should announce before removing the obsolete fields.
