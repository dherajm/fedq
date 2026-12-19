-- Q6 (TPC-H Q6): revenue gained from small discounted lines in 2022 (MongoDB only, highly selective)
SELECT SUM(gross_amount * discount) AS revenue
FROM order_items
WHERE ship_date >= DATE '2022-01-01'
  AND ship_date < DATE '2022-01-01' + INTERVAL '1' YEAR
  AND discount BETWEEN 0.05 AND 0.07
  AND quantity < 24;
