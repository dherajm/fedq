-- Q19 (TPC-H Q19): discounted revenue for three brand/packaging/quantity bands
-- (MongoDB + CSV; the join key is hidden inside the OR branches)
SELECT SUM(i.gross_amount * (1 - i.discount)) AS revenue
FROM order_items i, products p
WHERE (p.product_id = i.product_id AND p.brand = 'Leafline'
       AND p.packaging IN ('Small case', 'Small box', 'Small pack', 'Small packet')
       AND i.quantity >= 1 AND i.quantity <= 1 + 10 AND p.size_mm BETWEEN 10 AND 50
       AND i.ship_mode IN ('Air', 'Regular air') AND i.ship_instructions = 'Deliver in person')
   OR (p.product_id = i.product_id AND p.brand = 'Glacier'
       AND p.packaging IN ('Medium bag', 'Medium box', 'Medium packet', 'Medium pack')
       AND i.quantity >= 10 AND i.quantity <= 10 + 10 AND p.size_mm BETWEEN 10 AND 100
       AND i.ship_mode IN ('Air', 'Regular air') AND i.ship_instructions = 'Deliver in person')
   OR (p.product_id = i.product_id AND p.brand = 'Osprey'
       AND p.packaging IN ('Large case', 'Large box', 'Large pack', 'Large packet')
       AND i.quantity >= 20 AND i.quantity <= 20 + 10 AND p.size_mm BETWEEN 10 AND 150
       AND i.ship_mode IN ('Air', 'Regular air') AND i.ship_instructions = 'Deliver in person');
