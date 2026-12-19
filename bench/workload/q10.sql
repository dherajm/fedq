-- Q10 (TPC-H Q10): customers who returned the most in Q4 2021 (PostgreSQL + MongoDB, large group-by)
SELECT c.customer_id, c.name, SUM(i.gross_amount * (1 - i.discount)) AS returned_value,
       c.account_balance, co.name AS country, c.city, c.phone, c.email
FROM customers c, orders o, order_items i, countries co
WHERE c.customer_id = o.customer_id
  AND i.order_id = o.order_id
  AND o.order_date >= DATE '2021-10-01'
  AND o.order_date < DATE '2021-10-01' + INTERVAL '3' MONTH
  AND i.return_status = 'Returned'
  AND c.country_id = co.country_id
GROUP BY c.customer_id, c.name, c.account_balance, c.phone, co.name, c.city, c.email
ORDER BY returned_value DESC
LIMIT 20;
