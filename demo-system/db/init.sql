-- Seed data. Runs on every fresh start (docker compose down -v resets it).
CREATE TABLE products (id INT PRIMARY KEY, name TEXT NOT NULL, price NUMERIC(10, 2) NOT NULL);
INSERT INTO products SELECT g, 'product ' || g, (random() * 100)::NUMERIC(10, 2) FROM generate_series(1, 5000) g;

CREATE TABLE orders (
    id BIGSERIAL PRIMARY KEY,
    customer_id INT NOT NULL,
    product_id INT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 2 million rows, so a missing index makes queries slow.
INSERT INTO orders (customer_id, product_id, status, created_at)
SELECT (random() * 50000)::INT, (random() * 4999 + 1)::INT, 'processed', now() - random() * INTERVAL '90 days'
FROM generate_series(1, 2000000);

CREATE INDEX orders_customer_idx ON orders (customer_id);
ANALYZE;
