# How a connection keeps working after its first access token ends

A platform connected in the hub is read on a schedule, so what is kept has to outlast the access token. Facts below were read from the vendors' own pages on 2027-01-01.

| Platform | Access token | What the hub keeps | Refresh token |
|---|---|---|---|
| GA4, Search Console, Business Profile, Google Ads | about an hour | your Desktop app client and a refresh token | not replaced on use |
| QuickBooks Online | about an hour | your app's client and a refresh token | replaced from time to time, the new one stored |
| Xero | 30 minutes | your Web app's client and a refresh token | replaced on every use, the new one stored |
| Shopify, Dev Dashboard app | 24 hours | the app's client ID and secret | none: a new token is asked for |
| Shopify, expiring offline token | an hour | the app's client ID and secret and a refresh token | replaced on every use, the new one stored |
| Shopify, app made in the store admin | no end | the token you paste | none |
| Meta Ads | hours, about 60 days, or no end | the token you paste: a system user token can be set never to expire | none |
| Square | 30 days through OAuth | the token you paste: the personal access token of your own application | not used |

A bare access token is still accepted for Google, QuickBooks and Xero, for a short trial. The connect answer, the Access page and the refusal all say that it runs out. A bare Shopify token is kept as it is, and the Access page says what it can and cannot tell about it (below).

## How a renewal is made safe

`app/connectors/renewal.py` asks for an access token when a connector first needs one, again two minutes before it ends, and once more when a call answers 401. For a stored connection the renewal holds a row lock on `platform_connection` (`for no key update`, so the run's own figures can still be written), takes up whatever refresh token is stored at that moment, and writes a replaced one before it lets go. Two reads of one connection therefore never spend the same token twice, and a read that fails afterwards has already stored the new one. A token request whose answer is lost is sent again with the same refresh token: Google does not replace it, Xero still takes it for 30 minutes, and Intuit changes its value only about once a day.

When the vendor answers `invalid_grant`, the read stops, and the message says why a refresh token stops working and to update the connection's credentials.

## Google

Pages: https://developers.google.com/identity/protocols/oauth2, .../oauth2/native-app and .../oauth2/web-server.

- A refresh token stops working when access is revoked, when it has gone unused for six months, on a password change where Gmail scopes are held, past 100 live tokens for one account and client, when time based access ends, or when an administrator restricts the service.
- An app with an external user type and a publishing status of Testing is issued refresh tokens that expire in 7 days. The steps on the form say to publish it.
- A Desktop app client may use a loopback redirect, `http://127.0.0.1`. Nothing listens there, so the browser shows a page it cannot load and its address holds the code. The manual copy and paste (out of band) flow is no longer supported.
- The code and the refresh token are traded at `https://oauth2.googleapis.com/token`.

Renewal has been run against Google itself for GA4 and Search Console, and the code from the approval page was traded for a refresh token there for Search Console. Business Profile and Google Ads use the same code and have run against the stand-in only: Business Profile API access is granted on request, and no Google Ads account is held.

## QuickBooks Online

Pages: https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/faq and https://github.com/intuit/oauth-jsclient (README).

- The access token lasts an hour (3,600 seconds).
- A refresh can answer with a new refresh token (Intuit changes the value about every 24 hours). Always use the one from the most recent answer, since the one before it stops working.
- A refresh token is valid for 100 days, rolling: each use extends it. Five years is the hard limit, after which the company has to be connected again.
- Two refreshes with the same token at once can leave the second with `invalid_grant`, so a renewal holds the connection's row.
- The client id and secret go in a Basic header to `https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer`.
- Nothing here trades a code: the refresh token is made in Intuit's OAuth 2.0 Playground with your own app, and pasted. The Playground's redirect URI is `https://developer.intuit.com/v2/OAuth2Playground/RedirectUrl` (https://help.developer.intuit.com/s/article/Configuring-the-Oauth-2-0-Playground-for-QuickBooks-Online).
- Intuit's own Playground pages walk through a sandbox company. That it also serves a real company, with the production keys and that redirect URI, is from a third party's tool notes (https://pypi.org/project/karellen-qbo-mcp/) and has not been tried here.

Run against the stand-in only.

## Xero

Pages: https://developer.xero.com/documentation/guides/oauth2/auth-flow, .../scopes and https://developer.xero.com/faq/oauth2.

- The access token lasts 30 minutes. An unused refresh token expires after 60 days.
- A refresh answers with a new refresh token, and both must be saved. The old one can be retried for 30 minutes when the answer was lost.
- A code lasts 5 minutes and works once. The redirect address must be https, except `http://localhost` for testing, and `http://127.0.0.1` is refused.
- Scopes: `offline_access accounting.invoices.read accounting.settings.read accounting.banktransactions.read accounting.payments.read`, the granular scopes every Web app has had since March 2026. The scopes page puts `BankTransactions` under `accounting.banktransactions.read` and `Payments` under `accounting.payments.read`; the reconciliation check reads both. A connection approved before the last two were in the link holds only the first three: open the approval page again and paste the new code for the check to read.
- `GET https://api.xero.com/connections` lists the organisations an approval reached, which fills the organisation id when there is one.

Run against the stand-in only.

## Shopify

Pages, all under https://shopify.dev/docs/apps/build/authentication-authorization: access-tokens, access-tokens/client-credentials-grant, access-tokens/offline-access-tokens, access-tokens/authorization-code-grant, migrate-to-expiring-offline-access-tokens and legacy/admin-custom-apps. The code is `app/connectors/shopify_access.py`.

The Access page takes any one of three:

1. **An access token on its own.** An app made in the store admin gives a token that does not expire. No new app of that kind can be made, and the ones that exist keep working. A Dev Dashboard app's token ends within 24 hours. The pages say both begin `shpat_`; on a development store the client credentials token began `shpca_` and an authorization code token `shpua_`, and `currentAppInstallation` answered the same for each. So neither the prefix nor the API says whether a token ends, and the page says exactly that instead of guessing.
2. **A Dev Dashboard app's client ID and client secret** (client credentials grant). `POST https://{shop}.myshopify.com/admin/oauth/access_token` answers a token with `expires_in` 86399 and no refresh token. It works only when the app and the store are in the same organisation (`shop_not_permitted` otherwise).
3. **The same two with a refresh token** (an expiring offline token, `expiring=1` on the authorization code grant). The token lasts an hour. The refresh token lasts 90 days and each refresh answers a new one; the old one still works until the new one is used, or 30 days after its first use. `python install.py --expiring FILE` makes one for the development store.

- Shopify requires expiring tokens of public apps (new ones since 2026-04-01, and public apps still on non-expiring tokens are delisted from 2027-01-01) and of every app created on or after 2026-12-01. A token that never ends and is refused for that reason answers 403 with "Non-expiring access tokens are no longer accepted for the Admin API", which the hub says in those terms.
- The client secret is sent only to an address that passes the `*.myshopify.com` check.
- Nothing here migrates a non-expiring token: Shopify's token exchange for that ends the old token for good.

Run against a real development store on 2027-01-01: through the Access page and `POST /api/sync`, the store was connected with the client ID and secret (301 rows read), then with its stored non-expiring token (301 rows, and reported as "access token"), then with a refresh token made by `install.py --expiring` (301 rows on each of two reads, and the stored refresh token changed each time). A refused access token and one past its time were both renewed. The order fetch ran from the environment with the client ID and secret (12 orders), the token file rotated its refresh token twice, and a refresh token already replaced was refused with `invalid_grant`. The non-expiring token still answered after the expiring one was made. After the merge the price writer wrote a variant's existing price back using the client ID and secret, and the price stayed 629.95. The webhook subscription was not run, since it changes the store. The refusals the stand-in gives for a wrong secret, an unknown client ID and a dead refresh token are what that store answered. `shop_not_permitted` and `app_not_installed` are from the page; one store cannot produce them.

## Scripts on a clock

A script started by a clock finds a token in its environment that has usually ended. The sync scripts for GA4, Search Console, Business Profile, Google Ads, QuickBooks and Xero, `scripts/gbp_content.py`, `scripts/support_queue.py`, `scripts/price_watch.py`, `scripts/subscribe_shopify_webhooks.py` and `python -m app.affiliate.reconcile fetch` can be given what renews instead (`app/connectors/env_access.py`). `<PREFIX>` is `GA4`, `GSC`, `GBP`, `GOOGLE_ADS`, `QUICKBOOKS`, `XERO` or `SHOPIFY`.

| Set | For |
|---|---|
| `<PREFIX>_CLIENT_ID`, `<PREFIX>_CLIENT_SECRET`, `<PREFIX>_REFRESH_TOKEN` | Google, whose refresh token is not replaced |
| `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET` | a Shopify Dev Dashboard app |
| `<PREFIX>_TOKEN_FILE`, a JSON file with `client_id`, `client_secret`, `refresh_token` | any of them; the only way for QuickBooks, Xero and a Shopify refresh token, since the new one has to be written back |

A variable cannot keep a replaced refresh token, so one given for QuickBooks, Xero or Shopify is refused with the name of the file variable. The file is locked (a `.lock` file beside it) from before the token is spent until the new one is written, so two overlapping runs never spend the same one. Keep a refresh token in one place: a token used by both the hub and a file is replaced by whichever reads first. With neither set, the access token variable works as before.

Run on 2027-01-01: `sync_gsc.py` and `sync_ga4.py` against Google itself with a client ID, client secret and refresh token and no access token. The Shopify paths were run as above; the Business Profile, Google Ads, QuickBooks and Xero ones against stand-ins only.

## Meta

Pages: https://developers.facebook.com/docs/facebook-login/guides/access-tokens, .../access-tokens/get-long-lived, .../pages/access-tokens and the system users pages of the Marketing API.

- A user access token from the login flow is short lived (about one to two hours) and can be extended to about 60 days.
- A long lived Page access token, made from a long lived user token, has no expiry date and ends only under certain conditions. Page comments wants this one.
- A system user token, generated in Business settings, can be set not to expire, or to expire in 60 days (which some businesses are required to use).

## Square

Pages: https://developer.squareup.com/docs/build-basics/access-tokens and .../oauth-api/overview.

- An access token obtained through OAuth expires after 30 days. A refresh token from the code flow does not expire; one from the PKCE flow works once and lasts 90 days.
- The personal access token (Developer Console, the application, Credentials, Production access token) is what Square calls suitable for production use by a custom integration that reads your own account. That is the hub's case, so no refresh flow is built.
