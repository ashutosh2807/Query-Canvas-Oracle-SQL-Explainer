INSERT INTO final_report
SELECT a.emp_id,
       a.emp_name,
       d.department_name
FROM employees a,
     departments d
WHERE a.dept_id = d.dept_id(+);