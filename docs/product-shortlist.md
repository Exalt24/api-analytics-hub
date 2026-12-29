# Weekly product shortlist

A store owner picking new products needs the same few numbers for each candidate before spending on advertising. This takes a sheet of candidates and returns the shortlist with those numbers.

```
python scripts/product_shortlist.py docs/sample-candidates.csv
```

## Columns

`product`, `supplier`, `supplier_price`, `shipping` and `sell_price` are needed. `competitor_low` (the cheapest competitor price you saw) and `demand_note` (why you think it sells) are optional in the file, but a product without them is left out of the shortlist.

## The numbers

For an Australian store whose prices include GST, per unit sold:

| Figure | Worked out as |
|---|---|
| Landed cost | supplier price plus shipping |
| Margin per unit | sell price, less the GST inside it, less the card fee, less the landed cost without its GST |
| Margin | margin per unit divided by the sell price without GST |

The margin per unit is also the most that can be spent on advertising to sell one unit before the sale loses money.

## What keeps a product off the list

It loses money, its margin is under 30% (`--min-margin` changes this), it is priced more than 15% above the cheapest competitor, or nobody has written down a competitor price or any demand evidence.

## Limits

The card fee defaults (1.75% plus 30 cents) and the 10% GST are settings, not advice: check them against the store's own payment plan and tax position. `--not-gst-registered` stops both taking GST from the sale and claiming it on the cost. Refunds, returns and subscription fees are not included. The sample sheet is made up; no supplier or price in it is real. Nothing here reads a supplier or a store: the sheet is filled in by hand or from an export.
