WITH sales_cte AS (
    SELECT s.order_id,
           s.customer_id,
           s.amount,
           c.region
    FROM sales s
    LEFT JOIN customers c
        ON s.customer_id = c.customer_id
),
aggregated AS (
    SELECT region,
           SUM(amount) total_sales
    FROM sales_cte
    GROUP BY region
)
SELECT region,
       total_sales
FROM aggregated;