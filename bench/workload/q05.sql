-- Q5 (TPC-H Q5): revenue from local suppliers per Asian country in 2022 (PostgreSQL + MongoDB, 6 tables, cyclic)
SELECT co.name AS country, SUM(i.gross_amount * (1 - i.discount)) AS revenue
FROM customers c, orders o, order_items i, suppliers s, countries co, regions r
WHERE c.customer_id = o.customer_id
  AND i.order_id = o.order_id
  AND i.supplier_id = s.supplier_id
  AND c.country_id = s.country_id
  AND s.country_id = co.country_id
  AND co.region_id = r.region_id
  AND r.name = 'Asia'
  AND o.order_date >= DATE '2022-01-01'
  AND o.order_date < DATE '2022-01-01' + INTERVAL '1' YEAR
GROUP BY co.name
ORDER BY revenue DESC;
