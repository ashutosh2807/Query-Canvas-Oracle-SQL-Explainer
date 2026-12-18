MERGE INTO master_orders m
USING staging_orders s
ON (m.order_id = s.order_id)
WHEN MATCHED THEN
    UPDATE SET m.amount = s.amount
WHEN NOT MATCHED THEN
    INSERT (order_id, amount)
    VALUES (s.order_id, s.amount);
    