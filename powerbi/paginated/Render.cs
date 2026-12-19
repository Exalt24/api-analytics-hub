// Renders MonthlyStatement.rdlc to a PDF with the Report Viewer engine, from the four CSV files in powerbi/data.
// Usage: dotnet run --project powerbi/paginated -- <data folder> <report.rdlc> <output.pdf>
using System.Data;
using System.Globalization;
using Microsoft.Reporting.NETCore;

if (args.Length != 3)
{
    Console.Error.WriteLine("usage: <data folder> <report.rdlc> <output.pdf>");
    return 2;
}

var dataDir = args[0];
var inv = CultureInfo.InvariantCulture;

// metric key per connection comes from the fact file itself: each metric exists for one source only,
// so the day's figure for a metric is the sum of its rows.
var wanted = new[] { "net_sales", "orders", "ad_spend", "ad_purchase_value", "sessions" };
var isMoney = new HashSet<string> { "net_sales", "ad_spend", "ad_purchase_value" };
var perDay = new SortedDictionary<DateTime, Dictionary<string, decimal>>();

foreach (var line in File.ReadLines(Path.Combine(dataDir, "fact_snapshot.csv")).Skip(1))
{
    var p = line.Split(',');
    var key = p[2];
    if (!wanted.Contains(key)) continue;
    var day = DateTime.ParseExact(p[0], "yyyy-MM-dd", inv);
    var value = decimal.Parse(p[3], inv);
    if (isMoney.Contains(key)) value /= 100m;   // stored as integer cents, shown as dollars
    if (!perDay.TryGetValue(day, out var d)) perDay[day] = d = wanted.ToDictionary(k => k, _ => 0m);
    d[key] += value;
}

DataTable Table(bool daily)
{
    var t = new DataTable(daily ? "Daily" : "Monthly");
    t.Columns.Add("Month", typeof(string));
    t.Columns.Add("MonthLabel", typeof(string));
    if (daily)
    {
        t.Columns.Add("Day", typeof(DateTime));
        t.Columns.Add("DayLabel", typeof(string));
    }
    foreach (var c in new[] { "NetSales", "Orders", "AdSpend", "AdPurchaseValue", "Sessions" }) t.Columns.Add(c, typeof(decimal));
    return t;
}

var dailyTable = Table(true);
var monthlyTable = Table(false);
var monthTotals = new SortedDictionary<string, decimal[]>();

foreach (var (day, d) in perDay)
{
    var month = day.ToString("yyyy-MM", inv);
    var label = day.ToString("MMMM yyyy", inv);
    dailyTable.Rows.Add(month, label, day, day.ToString("ddd d MMM", inv),
        d["net_sales"], d["orders"], d["ad_spend"], d["ad_purchase_value"], d["sessions"]);
    if (!monthTotals.TryGetValue(month, out var m)) monthTotals[month] = m = new decimal[5];
    m[0] += d["net_sales"]; m[1] += d["orders"]; m[2] += d["ad_spend"]; m[3] += d["ad_purchase_value"]; m[4] += d["sessions"];
}
foreach (var (month, m) in monthTotals)
{
    var label = DateTime.ParseExact(month, "yyyy-MM", inv).ToString("MMMM yyyy", inv);
    monthlyTable.Rows.Add(month, label, m[0], m[1], m[2], m[3], m[4]);
}

using var report = new LocalReport();
using (var rdlc = File.OpenRead(args[1])) report.LoadReportDefinition(rdlc);
report.DataSources.Add(new ReportDataSource("Daily", dailyTable));
report.DataSources.Add(new ReportDataSource("Monthly", monthlyTable));
File.WriteAllBytes(args[2], report.Render("PDF"));
Console.WriteLine($"wrote {args[2]}: {dailyTable.Rows.Count} day rows, {monthlyTable.Rows.Count} months");
return 0;
