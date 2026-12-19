-- Q8 (TPC-H Q8): Brazilian suppliers' share of the Americas market for economy anodized steel
-- (CSV + PostgreSQL + MongoDB, 8 tables). The TPC-H FROM-subquery is flattened.
SELECT EXTRACT(YEAR FROM o.order_date) AS order_year,
       SUM(CASE WHEN sc.name = 'Brazil' THEN i.gross_amount * (1 - i.discount) ELSE 0 END)
         / SUM(i.gross_amount * (1 - i.discount)) AS market_share
FROM products p, suppliers s, order_items i, orders o, customers c, countries cc, countries sc, regions r
WHERE p.product_id = i.product_id
  AND s.supplier_id = i.supplier_id
  AND i.order_id = o.order_id
  AND o.customer_id = c.customer_id
  AND c.country_id = cc.country_id
  AND cc.region_id = r.region_id
  AND r.name = 'America'
  AND s.country_id = sc.country_id
  AND o.order_date BETWEEN DATE '2023-01-01' AND DATE '2024-12-31'
  AND p.product_line = 'Economy' AND p.finish = 'Anodized' AND p.material = 'Steel'
GROUP BY order_year
ORDER BY order_year;
