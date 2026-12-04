---
updatedAt: 2026-09-09T22:32:25.000Z
agentTools:
  siteIndex: https://developer-docs.amazon/llms.txt
  projectIndex: https://developer-docs.amazon/sp-api/llms.txt
---

# Connect to the SP-API

How to connect to the SP-API.

These instructions show you the steps to connect to the Selling Partner API (SP-API). For links to additional examples, refer to [SP-API SDKs](https://developer-docs.amazon.com/sp-api/docs/sp-api-sdks).

## Prerequisites

Before your application can connect to SP-API, you must:

* Register the application. For details, refer to [Registering your application](https://developer-docs.amazon.com/sp-api/docs/registering-your-application).
* Get the application authorized by a <<glossary:selling partner>> or, if you're a <<glossary:private developer>>, authorize it yourself. For details, refer to [Authorizing Selling Partner API applications](https://developer-docs.amazon.com/sp-api/docs/authorizing-selling-partner-api-applications).

## Step 1. Request a Login with Amazon access token

A Login with Amazon (LWA) <<glossary:access token>> authorizes your application to take certain actions on behalf of a <<glossary:selling partner>>. An LWA access token expires one hour after it is issued.

> 📘 Note
>
> An LWA access token must be included in calls to all operations *except* <<glossary:restricted operation>>s, which return Personally Identifiable Information (PII). When calling restricted operations, instead of including an LWA access token, you include a <<glossary:Restricted Data Token>> (RDT). For information about getting RDTs and calling restricted operations, refer to the [Tokens API Use Case Guide](https://developer-docs.amazon.com/sp-api/docs/tokens-api).

To request an LWA access token, make a secure HTTP POST to the LWA authentication server (`https://api.amazon.com/auth/o2/token`) with the following parameters:

| Name            | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | Required                                                                                                                                                                         |
| :-------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `grant_type`    | The type of access grant requested. Values:<br/>- `refresh_token`. Use this for calling operations that require authorization from a selling partner. All operations that are not [grantless operations](https://developer-docs.amazon.com/sp-api/docs/grantless-operations) require authorization from a selling partner. When specifying this value, include the `refresh_token` parameter.<br/>- `client_credentials`. Use this for calling [grantless operations](https://developer-docs.amazon.com/sp-api/docs/grantless-operations). When specifying this value, include the `scope` parameter. | Yes                                                                                                                                                                              |
| `refresh_token` | The LWA refresh token. Get this value when the selling partner authorizes your application. For more information, refer to [Authorizing Selling Partner API applications](https://developer-docs.amazon.com/sp-api/docs/authorizing-selling-partner-api-applications).                                                                                                                                                                                                                                                                                                                                | No. Include `refresh_token` for calling operations that require authorization from a selling partner. If you include `refresh_token`, do not include scope.                      |
| `scope`         | The scope of the LWA authorization grant. Values:<br/> <ul><li> [Notifications API](https://developer-docs.amazon/sp-api/reference/notifications-v1): `sellingpartnerapi::notifications`<li>[Application Management API](https://developer-docs.amazon/sp-api/reference/application-management-v2023-11-30): `sellingpartnerapi::client_credential:rotation` <li>[Tracking API](https://developer-docs.amazon/sp-api/reference/tracking-v2026-01-30): `sellingpartnerapi::shipments:track`</ul>                                                                                                       | No. Include scope for calling a [grantless operation](https://developer-docs.amazon.com/sp-api/docs/grantless-operations). If you include scope, do not include `refresh_token`. |
| `client_id`     | Get this value when you register your application. Refer to [Viewing your developer information](https://developer-docs.amazon.com/sp-api/docs/viewing-your-application-information-and-credentials).                                                                                                                                                                                                                                                                                                                                                                                                 | Yes                                                                                                                                                                              |
| `client_secret` | Get this value when you register your application. Refer to [Viewing your developer information](https://developer-docs.amazon.com/sp-api/docs/viewing-your-application-information-and-credentials).                                                                                                                                                                                                                                                                                                                                                                                                 | Yes                                                                                                                                                                              |

Example for calling an operation that requires selling partner authorization:

```http
POST /auth/o2/token HTTP/l.l
Host: api.amazon.com
Content-Type: application/x-www-form-urlencoded;charset=UTF-8
grant_type=refresh_token
&refresh_token=Aztr|...
&client_id=foodev
&client_secret=Y76SDl2F
```

Example for calling a <<glossary:grantless operation>>:

```http
POST /auth/o2/token HTTP/l.l
Host: api.amazon.com
Content-Type: application/x-www-form-urlencoded;charset=UTF-8
grant_type=client_credentials
&scope=sellingpartnerapi::notifications
&client_id=foodev
&client_secret=Y76SDl2F
```

> ⭐ Tip
>
> To avoid getting an untrusted certificate authority (CA) error when calling the LWA authorization server, be sure to update your trust store so that your application trusts the LWA authorization server.

A successful response includes the following values.

| Name            | Description                                                                        |
| :-------------- | :--------------------------------------------------------------------------------- |
| `access_token`  | The LWA access token. Maximum size: 2048 bytes.                                    |
| `token_type`    | The type of token returned. Must be *bearer*.                                      |
| `expires_in`    | The number of seconds before the LWA access token becomes invalid.                 |
| `refresh_token` | The LWA refresh token that you submitted in the request. Maximum size: 2048 bytes. |

```http
HTTP/l.l 200 OK
Content-Type: application/json;charset UTF-8
Cache-Control: no-store
Pragma:no-cache
{
  "access_token":"Atza|IQEBLjAsAhRmHjNgHpi0U-Dme37rR6CuUpSREXAMPLE",
  "token_type":"bearer",
  "expires_in":3600,
  "refresh_token":"Atzr|IQEBLzAtAhRPpMJxdwVz2Nn6f2y-tpJX2DeXEXAMPLE"
}
```

For more information, visit the [Authorization Code Grant](https://developer.amazon.com/docs/login-with-amazon/authorization-code-grant.html) page in the Login with Amazon documentation.

## Step 2. Construct an SP-API URI

An SP-API URI contains the following components.

| Name           | Description                                                                           | Example                                   |
| :------------- | :------------------------------------------------------------------------------------ | :---------------------------------------- |
| HTTP method    | The HTTP method.                                                                      | `GET`                                     |
| Endpoint       | An [SP-API endpoint](https://developer-docs.amazon.com/sp-api/docs/sp-api-endpoints). | `https://sellingpartnerapi-na.amazon.com` |
| Path           | Resource location.                                                                    | `/catalog/2022-04-01/items/{asin}`        |
| Query string   | The query parameters.                                                                 | `?marketplaceIds=ATVPDKIKX0DER`           |
| Path parameter | The path parameters.                                                                  | `EXAMPLEASIN`                             |

For example:

```http
GET https://sellingpartnerapi-na.amazon.com/catalog/2022-04-01/items/EXAMPLEASIN?marketplaceIds=ATVPDKIKX0DER
```

## Step 3. Add headers to the URI

Add headers to the URI that you constructed in [Step 2. Construct a Selling Partner API URI](https://developer-docs.amazon.com/sp-api/docs/connecting-to-the-selling-partner-api#step-2-construct-a-selling-partner-api-uri). Here are the HTTP headers to include in requests to the SP-API:

| Name                 | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| :------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `host`               | the Amazon store endpoint. Refer to [SP-API endpoints](https://developer-docs.amazon.com/sp-api/docs/sp-api-endpoints).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `x-amz-access-token` | The LWA access token. Refer to [Step 1. Request a Login with Amazon access token](https://developer-docs.amazon.com/sp-api/docs/connecting-to-the-selling-partner-api#step-1-request-a-login-with-amazon-access-token).<br/>**Note about restricted operations.** If you call a restricted operation, pass in an RDT here instead of an LWA access token. For information about getting RDTs and calling restricted operations, refer to the [Tokens API Use Case Guide](https://developer-docs.amazon.com/sp-api/docs/tokens-api) in the Tokens API Use Case Guide.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `x-amz-date`         | The date and time of your request.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `user-agent`         | Your application name, application version number, platform, and programming language. You must include a `user-agent` header in every request to the SP-API.<br>  • **Maximum length:** 500 characters.<br>  • **Minimum required information:** App name, version, and language.<br>  • **Optional:** You can add additional attributes separated by semicolons.<details><summary>How to assemble a <span class="notranslate">user-agent header</span></summary>Concatenate the following information:<br>  • Application name<br>  • Forward slash<br>  • Application version<br>  • Space<br>  • Opening parenthesis<br>  • Language name/value pair<br>  • Closing parentheses<br><br>Escape the following characters with a blackslash:<br>  • Backslash.<br>  • Forward slash in the application name.<br>  • Opening parenthesis in the application version.<br>  • Equal sign in the attribute name.<br>  • Closing parenthesis and semicolon in attribute values.<br><br>Examples:<br>  • <span class="notranslate">`AppId/AppVersionId (Language=LanguageNameAndOptionallyVersion)`</span><br>  • <span class="notranslate">`MySellingTool/2.0 (Language=Java/1.8.0.221; Platform=Windows/10)`</span><br>  • <span class="notranslate">`MyCompany/build16 (Language=Perl; Host=my.desktop.example.com)`</span></details> |

The following example shows how to call the SP-API with a URI and headers but no signing information:

```http
GET /catalog/2022-04-01/items/EXAMPLEASIN?marketplaceIds=ATVPDKIKX0DER HTTP/1.1
host: sellingpartnerapi-na.amazon.com
user-agent: My Selling Tool/2.0 (Language=Java/1.8.0.221;
Platform=Windows/10)
x-amz-access-token=Atza|IQEBLjAsAhRmHjNgHpi0U-Dme37rR6CuUpSREXAMPLE
x-amz-date: 20190430T123600Z
```