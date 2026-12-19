-- Q3 (TPC-H Q3): biggest unshipped orders of construction customers (PostgreSQL + MongoDB)
SELECT o.order_id, SUM(i.gross_amount * (1 - i.discount)) AS revenue, o.order_date, o.priority
FROM customers c, orders o, order_items i
WHERE c.segment = 'Construction'
  AND c.customer_id = o.customer_id
  AND i.order_id = o.order_id
  AND o.order_date < DATE '2023-03-15'
  AND i.ship_date > DATE '2023-03-15'
GROUP BY o.order_id, o.order_date, o.priority
ORDER BY revenue DESC, o.order_date
LIMIT 10;
