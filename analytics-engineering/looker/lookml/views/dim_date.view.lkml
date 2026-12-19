view: dim_date {
  sql_table_name: analytics.dim_date ;;

  dimension: date_day {
    primary_key: yes
    type: date
    sql: ${TABLE}.date_day ;;
  }

  dimension: month_name {
    type: string
    sql: ${TABLE}.month_name ;;
  }

  dimension: month_number {
    type: number
    sql: ${TABLE}.month_number ;;
  }

  dimension: year_number {
    type: number
    sql: ${TABLE}.year_number ;;
  }

  dimension: day_name {
    type: string
    sql: ${TABLE}.day_name ;;
  }

  dimension: is_weekend {
    type: yesno
    sql: ${TABLE}.is_weekend ;;
  }
}
