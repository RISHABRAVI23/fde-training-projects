-- Runs once, when the database volume is first created.
-- The tests use their own database, so they never touch the app's data.
CREATE DATABASE shortener_test OWNER app;
