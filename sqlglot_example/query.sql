SELECT *
FROM (
    SELECT employee, month, sales
    FROM employee_sales
)
PIVOT (
    SUM(sales)
    FOR month IN (
        'JAN' AS JAN,
        'FEB' AS FEB,
        'MAR' AS MAR
    )
)
ORDER BY employee;