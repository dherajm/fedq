-- Q9 (TPC-H Q9): profit on green products per supplier country and year
-- (all four sources: CSV, PostgreSQL, MongoDB, XML; composite join key). The FROM-subquery is flattened.
SELECT co.name AS country, EXTRACT(YEAR FROM o.order_date) AS order_year,
       SUM(i.gross_amount * (1 - i.discount) - ps.unit_cost * i.quantity) AS profit
FROM products p, suppliers s, order_items i, product_suppliers ps, orders o, countries co
WHERE s.supplier_id = i.supplier_id
  AND ps.supplier_id = i.supplier_id
  AND ps.product_id = i.product_id
  AND p.product_id = i.product_id
  AND o.order_id = i.order_id
  AND s.country_id = co.country_id
  AND p.color = 'Green'
GROUP BY co.name, order_year
ORDER BY country, order_year DESC;
