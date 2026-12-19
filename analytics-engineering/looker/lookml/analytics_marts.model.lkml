connection: "analytics_warehouse"

include: "/views/*.view.lkml"

label: "Analytics marts"

# One explore per fact table. Dimensions come from the dbt marts in analytics-engineering/dbt; money is stored in cents and shown in dollars by the measures.

explore: orders {
  label: "Orders"
  description: "One row per order line. Net revenue is the line's gross less the refund share allocated to it."

  join: dim_product {
    type: left_outer
    relationship: many_to_one
    sql_on: ${orders.product_id} = ${dim_product.product_id} ;;
  }

  join: dim_date {
    type: left_outer
    relationship: many_to_one
    sql_on: ${orders.order_raw} = ${dim_date.date_day} ;;
  }
}

explore: ad_spend {
  from: fct_ad_spend_daily
  label: "Ad spend"
  description: "One row per ad account, campaign and day, gap filled with zero days."

  join: dim_date {
    type: left_outer
    relationship: many_to_one
    sql_on: ${ad_spend.report_raw} = ${dim_date.date_day} ;;
  }
}
