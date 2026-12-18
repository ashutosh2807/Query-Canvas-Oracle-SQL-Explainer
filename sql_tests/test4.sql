WITH base_data AS (
    SELECT * FROM transactions
),
filtered AS (
    SELECT * FROM base_data
    WHERE amount > 1000
),
joined_data AS (
    SELECT f.*, c.customer_name
    FROM filtered f
    JOIN customers c
        ON f.customer_id = c.customer_id
)
SELECT * FROM joined_data;