view: orders {
  sql_table_name: analytics.fct_orders ;;

  dimension: order_line_id {
    primary_key: yes
    type: string
    sql: ${TABLE}.order_line_id ;;
  }

  dimension: order_id {
    type: string
    sql: ${TABLE}.order_id ;;
  }

  dimension: customer_id {
    type: string
    sql: ${TABLE}.customer_id ;;
  }

  dimension: product_id {
    type: string
    sql: ${TABLE}.product_id ;;
  }

  dimension: financial_status {
    type: string
    description: "paid, partially_refunded or refunded"
    sql: ${TABLE}.financial_status ;;
  }

  dimension: channel {
    type: string
    sql: ${TABLE}.channel ;;
  }

  dimension: is_first_order_for_customer {
    type: yesno
    sql: ${TABLE}.is_first_order_for_customer ;;
  }

  dimension: line_gross_cents {
    hidden: yes
    type: number
    sql: ${TABLE}.line_gross_cents ;;
  }

  dimension: allocated_refund_cents {
    hidden: yes
    type: number
    sql: ${TABLE}.allocated_refund_cents ;;
  }

  dimension: line_net_cents {
    hidden: yes
    type: number
    sql: ${TABLE}.line_net_cents ;;
  }

  dimension_group: order {
    type: time
    datatype: date
    timeframes: [raw, date, week, month, quarter, year]
    sql: ${TABLE}.order_date ;;
  }

  measure: order_count {
    type: count_distinct
    sql: ${order_id} ;;
    description: "Distinct orders"
  }

  measure: line_count {
    type: count
  }

  measure: units_sold {
    type: sum
    sql: ${TABLE}.quantity ;;
  }

  measure: gross_revenue {
    type: sum
    sql: ${line_gross_cents} / 100.0 ;;
    value_format_name: usd
  }

  measure: refunds {
    type: sum
    sql: ${allocated_refund_cents} / 100.0 ;;
    value_format_name: usd
  }

  measure: net_revenue {
    type: sum
    sql: ${line_net_cents} / 100.0 ;;
    value_format_name: usd
    description: "Gross less the refund share allocated to each line"
  }

  measure: new_customers {
    type: count_distinct
    sql: ${customer_id} ;;
    filters: [is_first_order_for_customer: "yes"]
  }

  measure: average_net_order_value {
    type: number
    sql: ${net_revenue} / NULLIF(${order_count}, 0) ;;
    value_format_name: usd
  }
}
