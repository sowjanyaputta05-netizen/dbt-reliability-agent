-- Downstream model that depends on stg_customers. Used so DRA's blast
-- radius engine has something interesting to traverse.
select
    customer_id,
    customer_name,
    upper(customer_name) as customer_name_upper
from {{ ref('stg_customers') }}
