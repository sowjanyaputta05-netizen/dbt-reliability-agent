-- Joins orders -> customers. Since stg_orders is broken, fct_orders
-- will be skipped on a real run; DRA's lineage engine still maps this
-- as downstream of the failure.
select
    o.order_id,
    o.customer_id,
    c.customer_name,
    o.amount
from {{ ref('stg_orders') }} o
left join {{ ref('stg_customers') }} c using (customer_id)
