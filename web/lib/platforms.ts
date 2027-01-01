/** The platforms' names as the Access page writes them (app/connectors/registry.py; tests/test_gap14_db.py keeps the two the same). */
export const PLATFORM_NAMES: Record<string, string> = {
  shopify: "Shopify",
  ga4: "Google Analytics 4",
  meta: "Meta Ads",
  gsc: "Google Search Console",
  google_ads: "Google Ads",
  tiktok: "TikTok Ads",
  gbp: "Google Business Profile",
  salesforce: "Salesforce",
  ninjaone: "NinjaOne (RMM)",
  autotask: "Autotask PSA",
  connectwise: "ConnectWise Manage (PSA)",
  harvest: "Harvest",
  msgraph: "Microsoft 365 (SharePoint, Teams)",
  square: "Square",
  quickbooks: "QuickBooks Online",
  amazon_sp_api: "Amazon Selling Partner API",
  shopee: "Shopee Open Platform",
  lazada: "Lazada Open Platform",
  tiktok_shop: "TikTok Shop Partner API",
  xero: "Xero",
  odoo: "Odoo",
  shopmonkey: "Shopmonkey",
  servicem8: "ServiceM8",
  servicetitan: "ServiceTitan",
};

/** The platforms whose figures are sales (app/api/main.py SALES_PLATFORMS; tests/test_dashboard_stub_shape.py holds the two together). */
export const SALES_PLATFORMS = ["shopify", "lazada", "shopee", "tiktok_shop", "amazon_sp_api"];
