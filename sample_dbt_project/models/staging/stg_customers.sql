-- A simple working staging model. Returns three customers.
with source as (
    select 1 as customer_id, 'Alice' as customer_name
    union all select 2, 'Bob'
    union all select 3, 'Carol'
)

select
    customer_id,
    customer_name
from source
