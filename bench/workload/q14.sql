-- Q14 (TPC-H Q14): share of September 2023 revenue from promotional products (MongoDB + CSV)
SELECT 100.00 * SUM(CASE WHEN p.product_line = 'Promo' THEN i.gross_amount * (1 - i.discount) ELSE 0 END)
       / SUM(i.gross_amount * (1 - i.discount)) AS promo_revenue_pct
FROM order_items i, products p
WHERE i.product_id = p.product_id
  AND i.ship_date >= DATE '2023-09-01'
  AND i.ship_date < DATE '2023-09-01' + INTERVAL '1' MONTH;
