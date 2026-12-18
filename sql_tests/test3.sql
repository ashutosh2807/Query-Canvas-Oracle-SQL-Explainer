INSERT INTO global_summary
SELECT * FROM region_a
UNION
SELECT * FROM region_b
UNION
SELECT * FROM region_c;