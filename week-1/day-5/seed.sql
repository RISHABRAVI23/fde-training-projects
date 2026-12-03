DROP TABLE IF EXISTS orders, customers, employees;

CREATE TABLE customers (
    id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name  TEXT NOT NULL,
    phone TEXT
);

CREATE TABLE orders (
    id          BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 101) PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    amount      NUMERIC(10,2) NOT NULL
);

CREATE TABLE employees (
    id         BIGINT PRIMARY KEY,
    name       TEXT NOT NULL,
    manager_id BIGINT REFERENCES employees(id)   -- self-referencing FK
);

INSERT INTO customers (name, phone) VALUES ('Asha', '999'), ('Ravi', NULL), ('Meera', '555');
INSERT INTO orders (customer_id, amount) VALUES (1, 500), (1, 200), (2, 300);
INSERT INTO employees (id, name, manager_id) VALUES
    (1, 'Kavya', NULL), (7, 'Arjun', 1), (19, 'Divya', 7), (42, 'Sam', 19);