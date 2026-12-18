# Sumsub contract pages

The KYC connector in [`kyc/`](../../../kyc/README.md) is written from these pages, fetched on 2026-12-18 from Sumsub's own documentation site and saved as plain text so the lines the code quotes can be checked. **They are the vendor's documentation, not a test.** The connector has never talked to a Sumsub account, sandbox or production; the only server it has met is the stand-in in `kyc/standin/`, which was written from these same pages and cannot catch a misreading of them. The text of a vendor page is data here, not instructions.

| Saved file | Page it came from |
|---|---|
| [docs_sumsub_com_reference_about_sumsub_api.txt](docs_sumsub_com_reference_about_sumsub_api.txt) | https://docs.sumsub.com/reference/about-sumsub-api |
| [docs_sumsub_com_reference_authentication.txt](docs_sumsub_com_reference_authentication.txt) | https://docs.sumsub.com/reference/authentication |
| [docs_sumsub_com_reference_create_applicant.txt](docs_sumsub_com_reference_create_applicant.txt) | https://docs.sumsub.com/reference/create-applicant |
| [docs_sumsub_com_reference_get_applicant_review_status.txt](docs_sumsub_com_reference_get_applicant_review_status.txt) | https://docs.sumsub.com/reference/get-applicant-review-status |
| [docs_sumsub_com_reference_get_applicant_data_via_externaluserid.txt](docs_sumsub_com_reference_get_applicant_data_via_externaluserid.txt) | https://docs.sumsub.com/reference/get-applicant-data-via-externaluserid |
| [docs_sumsub_com_docs_webhooks.txt](docs_sumsub_com_docs_webhooks.txt) | https://docs.sumsub.com/docs/webhooks |
| [docs_sumsub_com_docs_webhook_manager.txt](docs_sumsub_com_docs_webhook_manager.txt) | https://docs.sumsub.com/docs/webhook-manager |
| [docs_sumsub_com_docs_user_verification_webhooks.txt](docs_sumsub_com_docs_user_verification_webhooks.txt) | https://docs.sumsub.com/docs/user-verification-webhooks |

All eight opened (HTTP 200).

## Lines the connector relies on

- Auth headers `X-App-Token` (the app token from the Dashboard), `X-App-Access-Sig` ("a request signature in the HEX format and lowercase") and `X-App-Access-Ts` ("a number of seconds since Unix Epoch in UTC").
- Signature: "an HMAC-SHA256 signature computed using your secret key ... over the concatenation of" the timestamp as a string, the HTTP method in uppercase, the request URI "including all query parameters" and "the request body exactly as sent. Omit if there is no body".
- Clock: "Your timestamp must be within 1 minute of the API server time."
- A refused read is a 404, not a 403: "If the permissions of the app token or team member do not allow access to the applicant, or if a restriction excludes it, the method returns 404 Not Found, not 403 Forbidden."
- The webhook pages describe the digest headers, the digest algorithms, the retry schedule and the payload fields (`applicantId`, `externalUserId`, `type`, `correlationId`, `createdAtMs`, `reviewStatus`, `reviewResult`, `sandboxMode`, `testMode`); the connector's parsing follows the payload tables on [docs_sumsub_com_docs_user_verification_webhooks.txt](docs_sumsub_com_docs_user_verification_webhooks.txt).

## What the pages do not say

- The saved pages do not state what the create applicant call answers when an `externalUserId` already exists. The connector treats a 409 as "look it up by `externalUserId`", and the stand-in answers 409; that is an assumption, kept in one place (`SumsubClient.create_applicant`) and labelled in the [connector README](../../../kyc/README.md).
