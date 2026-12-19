view: fct_ad_spend_daily {
  sql_table_name: analytics.fct_ad_spend_daily ;;

  dimension: ad_day_key {
    primary_key: yes
    type: string
    sql: ${TABLE}.account_id || '|' || ${TABLE}.campaign_id || '|' || ${TABLE}.date_day ;;
  }

  dimension: account_id {
    type: string
    sql: ${TABLE}.account_id ;;
  }

  dimension: campaign_id {
    type: string
    sql: ${TABLE}.campaign_id ;;
  }

  dimension: campaign_name {
    type: string
    sql: ${TABLE}.campaign_name ;;
  }

  dimension: is_gap_filled {
    type: yesno
    sql: ${TABLE}.is_gap_filled ;;
  }

  dimension: spend_cents {
    hidden: yes
    type: number
    sql: ${TABLE}.spend_cents ;;
  }

  dimension: purchase_value_cents {
    hidden: yes
    type: number
    sql: ${TABLE}.purchase_value_cents ;;
  }

  dimension_group: report {
    type: time
    datatype: date
    timeframes: [raw, date, week, month, quarter, year]
    sql: ${TABLE}.date_day ;;
  }

  measure: spend {
    type: sum
    sql: ${spend_cents} / 100.0 ;;
    value_format_name: usd
  }

  measure: purchase_value {
    type: sum
    sql: ${purchase_value_cents} / 100.0 ;;
    value_format_name: usd
  }

  measure: impressions {
    type: sum
    sql: ${TABLE}.impressions ;;
  }

  measure: clicks {
    type: sum
    sql: ${TABLE}.clicks ;;
  }

  measure: roas {
    type: number
    sql: ${purchase_value} / NULLIF(${spend}, 0) ;;
    value_format_decimal: 2
    description: "Purchase value over spend for the rows in view"
  }

  measure: click_through_rate {
    type: number
    sql: ${clicks} / NULLIF(${impressions}, 0) ;;
    value_format_name: percent_2
  }
}
