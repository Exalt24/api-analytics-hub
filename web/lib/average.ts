/**
 * The one rounding rule for an average of money: to the minor unit, half up (away from zero), as the monthly deck does it
 * (app/report/monthly.py). The dashboard, the day table, the CSV, the Excel file and the PDF all ask here, so they cannot
 * print a different cent. Whole numbers only, so an exact half is never lost to a binary fraction.
 */
export function averageMinor(total: bigint, count: bigint): bigint {
  const size = (2n * (total < 0n ? -total : total) + count) / (2n * count);
  return total < 0n ? -size : size;
}
