-- Q1 (TPC-H Q1): order-line summary by return and line status (MongoDB only)
SELECT return_status, line_status,
       SUM(quantity) AS total_qty,
       SUM(gross_amount) AS gross_amount,
       SUM(gross_amount * (1 - discount)) AS net_amount,
       SUM(gross_amount * (1 - discount) * (1 + tax)) AS net_with_tax,
       AVG(quantity) AS avg_qty,
       AVG(gross_amount) AS avg_amount,
       AVG(discount) AS avg_discount,
       COUNT(*) AS line_count
FROM order_items
WHERE ship_date <= DATE '2026-12-01' - INTERVAL '90' DAY
GROUP BY return_status, line_status
ORDER BY return_status, line_status;
