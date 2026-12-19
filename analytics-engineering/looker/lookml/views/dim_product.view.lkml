view: dim_product {
  sql_table_name: analytics.dim_product ;;

  dimension: product_id {
    primary_key: yes
    type: string
    sql: ${TABLE}.product_id ;;
  }

  dimension: product_name {
    type: string
    sql: ${TABLE}.product_name ;;
  }

  dimension: category {
    type: string
    sql: ${TABLE}.category ;;
  }

  dimension: price_band {
    type: string
    sql: ${TABLE}.price_band ;;
  }

  dimension: active {
    type: yesno
    sql: ${TABLE}.active ;;
  }

  dimension: net_revenue_rank_in_category {
    type: number
    sql: ${TABLE}.net_revenue_rank_in_category ;;
  }

  measure: product_count {
    type: count
  }
}
