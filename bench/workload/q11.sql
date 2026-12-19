-- Q11 (TPC-H Q11): stock value held by German suppliers per product (XML + PostgreSQL).
-- The TPC-H HAVING subquery is replaced by a fixed threshold.
SELECT ps.product_id, SUM(ps.unit_cost * ps.stock_qty) AS stock_value
FROM product_suppliers ps, suppliers s, countries co
WHERE ps.supplier_id = s.supplier_id
  AND s.country_id = co.country_id
  AND co.name = 'Germany'
GROUP BY ps.product_id
HAVING SUM(ps.unit_cost * ps.stock_qty) > 5000000
ORDER BY stock_value DESC;
