# E-commerce schema (Day 5)

Decisions are Rishab's (quick-answer list); Claude turned them into tables.
Anything marked **(Claude's choice)** was not in the list: verify those especially.

## Conventions
- **Null?:** `NO` = `NOT NULL`.
- Every `id` is `BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY`.
- Money is **integer paise** in `BIGINT` columns named `*_paise` (₹12.50 → `1250`). One currency (INR) assumed.
- Every timestamp is `TIMESTAMPTZ`.
- `DEFAULT now()` on `updated_at` only fills it on INSERT; the app (or a trigger) must set it on UPDATE.

---

## Design decisions

1. **Categories:** a product can be in **several** categories → junction table `product_categories`. **No** sub-categories (flat list, no recursive CTE needed).
2. **Price paid:** `order_items.unit_price_paise`, copied from `products.price_paise` at checkout. The product's price can change later; the order's history must not.
3. **Money and time:** integer paise (`BIGINT`); `TIMESTAMPTZ`.
4. **Payments:** **exactly one** payment row per order (`UNIQUE (order_id)`). Statuses `pending, succeeded, failed, refunded` (CHECK). Method `card, upi, netbanking, cod` (CHECK).
5. **Deletes:** users are **soft-deleted** (`deleted_at`), so their orders stay. Products are never deleted, only hidden (`is_active = false`); `order_items → products` is `RESTRICT`. `order_items → orders` is `RESTRICT`, so orders are effectively never deleted (cancel via `status`).
6. **Key type:** `BIGINT IDENTITY`: smaller and faster than UUID; IDs are not exposed as secrets here.

7. **Addresses:** an `addresses` table (a saved address book). To keep order history correct, addresses are **immutable** **(Claude's choice)**: editing an address inserts a new row and sets `deleted_at` on the old one. Old orders keep pointing at the old row, so they still show where they were actually shipped.

---

## Tables

### users
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| email | TEXT | NO | — | login identifier. Unique **case-insensitively among active users**: see Indexes **(Claude's choice: a deleted user's email can sign up again)** |
| password_hash | TEXT | NO | — | bcrypt/argon2 output; never the password itself |
| full_name | TEXT | NO | — | `CHECK (length(full_name) BETWEEN 1 AND 100)` (display/shipping name; replaces your `username`, since email is the login) |
| phone | TEXT | YES | — | optional |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| updated_at | TIMESTAMPTZ | NO | `now()` | |
| deleted_at | TIMESTAMPTZ | YES | — | NULL = active; a timestamp = soft-deleted, and *when* |

### addresses
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| user_id | BIGINT | NO | — | FK → users(id) `ON DELETE RESTRICT` |
| label | TEXT | YES | — | optional: "Home", "Work" |
| recipient_name | TEXT | NO | — | can differ from the user (a gift) |
| phone | TEXT | NO | — | for the courier |
| line1 | TEXT | NO | — | |
| line2 | TEXT | YES | — | |
| city | TEXT | NO | — | |
| state | TEXT | NO | — | |
| pincode | TEXT | NO | — | `CHECK (pincode ~ '^[0-9]{6}$')`: TEXT, not INT (it's a code, not a number) |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| deleted_at | TIMESTAMPTZ | YES | — | set when the user deletes **or edits** it (edit = new row) |

No `updated_at`: rows are never updated (immutable). The database can't enforce that with a constraint; the app must (or a trigger / a revoked UPDATE permission).

### categories
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| name | TEXT | NO | — | `UNIQUE`, `CHECK (length(name) BETWEEN 1 AND 50)` |
| created_at | TIMESTAMPTZ | NO | `now()` | |

### products
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK (the SKU is *not* the PK, so a SKU can change without touching every FK) |
| sku | TEXT | NO | — | `UNIQUE`; one product = one SKU (no variants) |
| name | TEXT | NO | — | `CHECK (length(name) BETWEEN 1 AND 200)`; not unique |
| description | TEXT | NO | `''` | |
| price_paise | BIGINT | NO | — | **current** price. `CHECK (price_paise > 0)`: no free products |
| stock | INT | NO | `0` | `CHECK (stock >= 0)`: the database refuses to oversell |
| is_active | BOOLEAN | NO | `true` | false = discontinued (hidden from the shop, kept for old orders) |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| updated_at | TIMESTAMPTZ | NO | `now()` | |

### product_categories (junction)
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| product_id | BIGINT | NO | — | FK → products(id) `ON DELETE CASCADE` **(Claude's choice: a link means nothing without both sides)** |
| category_id | BIGINT | NO | — | FK → categories(id) `ON DELETE CASCADE` |

PK = `(product_id, category_id)`: a product is in a category at most once.

### orders
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| user_id | BIGINT | NO | — | FK → users(id) `ON DELETE RESTRICT` (users are soft-deleted, so a real delete should never happen) |
| status | TEXT | NO | `'pending'` | `CHECK (status IN ('pending','paid','shipped','delivered','cancelled'))` |
| total_paise | BIGINT | NO | — | `CHECK (total_paise > 0)`. **Deliberate denormalisation:** a copy of `SUM(quantity * unit_price_paise)`, written in the same transaction as the items |
| shipping_address_id | BIGINT | NO | — | FK → addresses(id) `ON DELETE RESTRICT`. Safe for history because addresses are immutable |
| created_at | TIMESTAMPTZ | NO | `now()` | when the order was placed |
| updated_at | TIMESTAMPTZ | NO | `now()` | |

### order_items
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| order_id | BIGINT | NO | — | FK → orders(id) `ON DELETE RESTRICT` |
| product_id | BIGINT | NO | — | FK → products(id) `ON DELETE RESTRICT` |
| quantity | INT | NO | — | `CHECK (quantity > 0)` |
| unit_price_paise | BIGINT | NO | — | price **at purchase**; `CHECK (unit_price_paise > 0)` |

PK = `(order_id, product_id)`: the same product appears once per order; buy more by raising `quantity`.

### payments
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| order_id | BIGINT | NO | — | FK → orders(id) `ON DELETE RESTRICT`; `UNIQUE`: one payment per order |
| amount_paise | BIGINT | NO | — | `CHECK (amount_paise > 0)` |
| method | TEXT | NO | — | `CHECK (method IN ('card','upi','netbanking','cod'))` |
| status | TEXT | NO | `'pending'` | `CHECK (status IN ('pending','succeeded','failed','refunded'))` |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| updated_at | TIMESTAMPTZ | NO | `now()` | |

---

## Multi-column constraints

| Table | Constraint name | Rule | Why |
|---|---|---|---|
| product_categories | product_categories_pkey | `PRIMARY KEY (product_id, category_id)` | no duplicate links |
| order_items | order_items_pkey | `PRIMARY KEY (order_id, product_id)` | decision 16a: one row per product per order |

---

## Indexes (beyond PKs and UNIQUEs, which get one automatically)

| Table | Columns (in order) | Kind | Which query it serves |
|---|---|---|---|
| users | `lower(email)` `WHERE deleted_at IS NULL` | **unique**, expression + partial | login lookup; case-insensitive uniqueness among active users |
| addresses | `(user_id)` `WHERE deleted_at IS NULL` | B-tree, partial | "my saved addresses" at checkout |
| product_categories | `(category_id)` | B-tree | "products in category X"; the top-3-per-category query. (The PK starts with `product_id`, so it can't serve this.) |
| orders | `(user_id, created_at)` | B-tree | "my orders, newest first" (also covers the FK) |
| orders | `(created_at)` | B-tree | "orders last month" for revenue reports |
| order_items | `(product_id)` | B-tree | "sales of product X"; also makes the FK `RESTRICT` check fast |

Not needed: `order_items(order_id)` (the PK starts with it), `payments(order_id)` (its UNIQUE already made one).

---

## ER diagram

```mermaid
erDiagram
    USERS ||--o{ ORDERS : places
    USERS ||--o{ ADDRESSES : saves
    ADDRESSES ||--o{ ORDERS : "ships to"
    ORDERS ||--|{ ORDER_ITEMS : contains
    PRODUCTS ||--o{ ORDER_ITEMS : "appears in"
    ORDERS ||--o| PAYMENTS : "paid by"
    PRODUCTS ||--o{ PRODUCT_CATEGORIES : "is in"
    CATEGORIES ||--o{ PRODUCT_CATEGORIES : groups
```

Reading it:
- A user places zero or more orders;    each order belongs to exactly one user.
- An order contains **one or more** items (`|{`). **The database cannot enforce "at least one"**: no FK or CHECK can. The app creates the order and its items in one transaction.
- An order has **zero or one** payment (`o|`): zero before checkout completes, one at most (decision 17b).
- Products and categories are many-to-many through `PRODUCT_CATEGORIES`.

---


## Your original draft (kept for reference)

### users
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
|id|BIGINT|NOT NULL| ---- |UNIQUE GENERATED ALWAYS AS IDENTITY PRIMARY KEY|
|username|TEXT|NOT NULL| --- | Name'| MAX-LENGTH = 50 characters |
|email|TEXT| --- | --- | --- |
|created_at|TIMESTAMPTZ| --- | --- | --- |
|deleted|BOOLEAN| DEFAULT = False | NOT NULL | --- |

