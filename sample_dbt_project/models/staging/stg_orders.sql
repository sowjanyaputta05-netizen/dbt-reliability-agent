-- INTENTIONALLY BROKEN: references column `customr_id` which doesn't exist
-- in the source (typo of `customer_id`). dbt run will fail with a
-- "column does not exist" error — exactly what DRA's schema_drift
-- heuristic is meant to catch.
with source as (
    select 1 as order_id, 1 as customer_id, 99.50 as amount
    union all select 2, 1, 12.00
    union all select 3, 2, 200.00
    union all select 4, 3, 7.25
)

select
    order_id,
    customr_id,  -- DRA: typo, should be customer_id
    amount
from source
