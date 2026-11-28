# Reconciliation: marts against the report numbers

Compared: warehouse schema ae_plant. Report numbers: powerbi/data/fact_snapshot.csv (what the Power BI report reads). Mart numbers: fct_orders and fct_ad_spend_daily. Sample data.

**42 comparisons: 27 match, 11 differ for the known refund timing reason, 4 unexplained.**

## Variances

| Figure | Period | Report | Marts | Difference | Status |
|---|---|---|---|---|---|
| gross sales | 2026-09 | $61,567.50 | $62,479.50 | $912.00 | UNEXPLAINED |
| gross sales | whole period | $330,145.50 | $331,057.50 | $912.00 | UNEXPLAINED |
| refunds | 2026-05 | $440.00 | $500.91 | $60.91 | EXPLAINED |
| refunds | 2026-06 | $315.00 | $379.67 | $64.67 | EXPLAINED |
| refunds | 2026-07 | $350.00 | $349.42 | -$0.58 | EXPLAINED |
| refunds | 2026-08 | $405.00 | $280.00 | -$125.00 | EXPLAINED |
| refunds | 2026-09 | $255.00 | $429.06 | $174.06 | EXPLAINED |
| refunds | 2026-10 | $350.00 | $175.94 | -$174.06 | EXPLAINED |
| net sales | 2026-05 | $42,306.50 | $42,245.59 | -$60.91 | EXPLAINED |
| net sales | 2026-06 | $46,534.00 | $46,469.33 | -$64.67 | EXPLAINED |
| net sales | 2026-07 | $52,934.00 | $52,934.58 | $0.58 | EXPLAINED |
| net sales | 2026-08 | $57,144.00 | $57,269.00 | $125.00 | EXPLAINED |
| net sales | 2026-09 | $61,312.50 | $62,050.44 | $737.94 | UNEXPLAINED |
| net sales | 2026-10 | $67,799.50 | $67,973.56 | $174.06 | EXPLAINED |
| net sales | whole period | $328,030.50 | $328,942.50 | $912.00 | UNEXPLAINED |

## In plain English

- Gross sales for 2026-09: the report shows $61,567.50, the marts show $62,479.50, so the marts are $912.00 higher. Why: this figure is not touched by refund timing, so the two should agree exactly.
- Gross sales for the whole period: the report shows $330,145.50, the marts show $331,057.50, so the marts are $912.00 higher. Why: this figure is not touched by refund timing, so the two should agree exactly.
- Refunds for 2026-05: the report shows $440.00, the marts show $500.91, so the marts are $60.91 higher. Why: refund timing. The report counts a refund on the day the money went back ($440.00 in 2026-05); the marts count it on the day of the order it belongs to ($500.91 for orders placed in 2026-05). The gap is exactly the difference between those two, worked out from the raw refunds.
- Refunds for 2026-06: the report shows $315.00, the marts show $379.67, so the marts are $64.67 higher. Why: refund timing. The report counts a refund on the day the money went back ($315.00 in 2026-06); the marts count it on the day of the order it belongs to ($379.67 for orders placed in 2026-06). The gap is exactly the difference between those two, worked out from the raw refunds.
- Refunds for 2026-07: the report shows $350.00, the marts show $349.42, so the marts are $0.58 lower. Why: refund timing. The report counts a refund on the day the money went back ($350.00 in 2026-07); the marts count it on the day of the order it belongs to ($349.42 for orders placed in 2026-07). The gap is exactly the difference between those two, worked out from the raw refunds.
- Refunds for 2026-08: the report shows $405.00, the marts show $280.00, so the marts are $125.00 lower. Why: refund timing. The report counts a refund on the day the money went back ($405.00 in 2026-08); the marts count it on the day of the order it belongs to ($280.00 for orders placed in 2026-08). The gap is exactly the difference between those two, worked out from the raw refunds.
- Refunds for 2026-09: the report shows $255.00, the marts show $429.06, so the marts are $174.06 higher. Why: refund timing. The report counts a refund on the day the money went back ($255.00 in 2026-09); the marts count it on the day of the order it belongs to ($429.06 for orders placed in 2026-09). The gap is exactly the difference between those two, worked out from the raw refunds.
- Refunds for 2026-10: the report shows $350.00, the marts show $175.94, so the marts are $174.06 lower. Why: refund timing. The report counts a refund on the day the money went back ($350.00 in 2026-10); the marts count it on the day of the order it belongs to ($175.94 for orders placed in 2026-10). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for 2026-05: the report shows $42,306.50, the marts show $42,245.59, so the marts are $60.91 lower. Why: refund timing. The report counts a refund on the day the money went back ($440.00 in 2026-05); the marts count it on the day of the order it belongs to ($500.91 for orders placed in 2026-05). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for 2026-06: the report shows $46,534.00, the marts show $46,469.33, so the marts are $64.67 lower. Why: refund timing. The report counts a refund on the day the money went back ($315.00 in 2026-06); the marts count it on the day of the order it belongs to ($379.67 for orders placed in 2026-06). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for 2026-07: the report shows $52,934.00, the marts show $52,934.58, so the marts are $0.58 higher. Why: refund timing. The report counts a refund on the day the money went back ($350.00 in 2026-07); the marts count it on the day of the order it belongs to ($349.42 for orders placed in 2026-07). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for 2026-08: the report shows $57,144.00, the marts show $57,269.00, so the marts are $125.00 higher. Why: refund timing. The report counts a refund on the day the money went back ($405.00 in 2026-08); the marts count it on the day of the order it belongs to ($280.00 for orders placed in 2026-08). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for 2026-09: the report shows $61,312.50, the marts show $62,050.44, so the marts are $737.94 higher. Why: this is not the refund timing effect.
- Net sales for 2026-10: the report shows $67,799.50, the marts show $67,973.56, so the marts are $174.06 higher. Why: refund timing. The report counts a refund on the day the money went back ($350.00 in 2026-10); the marts count it on the day of the order it belongs to ($175.94 for orders placed in 2026-10). The gap is exactly the difference between those two, worked out from the raw refunds.
- Net sales for the whole period: the report shows $328,030.50, the marts show $328,942.50, so the marts are $912.00 higher. Why: this is not the refund timing effect.

Agree to the cent (27 comparisons): 7 orders; 5 gross sales; 1 refunds; 7 ad spend; 7 ad purchase value (each figure is compared for every month and for the whole period).

## Days the ad platform claims more than the store sold

- 2026-06-10: report and marts both show the ad platform claiming $912.34 more purchase value than the store's net sales.
- 2026-08-04: the report shows $912.34 over, the marts show $916.78 over (explained: the same refund timing effect on that day ($4.44)).
- 2026-09-28: report and marts both show the ad platform claiming $912.34 more purchase value than the store's net sales.
