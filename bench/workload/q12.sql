-- Q12 (TPC-H Q12): late deliveries by shipping mode and order priority
-- (MongoDB only; column-to-column filters stay in the engine)
SELECT i.ship_mode,
       SUM(CASE WHEN o.priority = 'Urgent' OR o.priority = 'High' THEN 1 ELSE 0 END) AS high_priority_lines,
       SUM(CASE WHEN o.priority <> 'Urgent' AND o.priority <> 'High' THEN 1 ELSE 0 END) AS low_priority_lines
FROM orders o, order_items i
WHERE o.order_id = i.order_id
  AND i.ship_mode IN ('Mail', 'Ship')
  AND i.commit_date < i.receipt_date
  AND i.ship_date < i.commit_date
  AND i.receipt_date >= DATE '2022-01-01'
  AND i.receipt_date < DATE '2022-01-01' + INTERVAL '1' YEAR
GROUP BY i.ship_mode
ORDER BY i.ship_mode;
