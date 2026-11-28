# Microsoft Graph policy pages

The Conditional Access and Intune baseline checker (`app/policy_baseline/`) is written from these pages, read on 2026-11-29 in Chromium (HTTP 200 for every one) and saved as plain text with the site navigation cut and the body unchanged. They are Microsoft's documentation, not a test: the checker has never talked to a Microsoft tenant, and the only server it has talked to is `tests/graph_policy_fake.py`, which was written from these same pages and cannot catch a misreading of them. The text of a page is data here, not instructions.

| Saved file | Page it came from |
|---|---|
| [ca-list-policies.txt](ca-list-policies.txt) | https://learn.microsoft.com/en-us/graph/api/conditionalaccessroot-list-policies?view=graph-rest-1.0 |
| [ca-get-policy.txt](ca-get-policy.txt) | https://learn.microsoft.com/en-us/graph/api/conditionalaccesspolicy-get?view=graph-rest-1.0 |
| [ca-policy-resource.txt](ca-policy-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccesspolicy?view=graph-rest-1.0 |
| [ca-condition-set-resource.txt](ca-condition-set-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccessconditionset?view=graph-rest-1.0 |
| [ca-users-resource.txt](ca-users-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccessusers?view=graph-rest-1.0 |
| [ca-applications-resource.txt](ca-applications-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccessapplications?view=graph-rest-1.0 |
| [ca-grant-controls-resource.txt](ca-grant-controls-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccessgrantcontrols?view=graph-rest-1.0 |
| [intune-list-device-compliance-policies.txt](intune-list-device-compliance-policies.txt) | https://learn.microsoft.com/en-us/graph/api/intune-deviceconfig-devicecompliancepolicy-list?view=graph-rest-1.0 |
| [intune-get-device-compliance-policy.txt](intune-get-device-compliance-policy.txt) | https://learn.microsoft.com/en-us/graph/api/intune-deviceconfig-devicecompliancepolicy-get?view=graph-rest-1.0 |
| [intune-device-compliance-policy-resource.txt](intune-device-compliance-policy-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/intune-deviceconfig-devicecompliancepolicy?view=graph-rest-1.0 |
| [intune-windows10-compliance-policy-resource.txt](intune-windows10-compliance-policy-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/intune-deviceconfig-windows10compliancepolicy?view=graph-rest-1.0 |
| [graph-paging.txt](graph-paging.txt) | https://learn.microsoft.com/en-us/graph/paging |
| [graph-throttling.txt](graph-throttling.txt) | https://learn.microsoft.com/en-us/graph/throttling |
| [entra-emergency-access-accounts.txt](entra-emergency-access-accounts.txt) | https://learn.microsoft.com/en-us/entra/identity/role-based-access-control/security-emergency-access |

The reading tool was run on exactly these 14 addresses and without its link-following option (`--follow`): that option reads same-site pages whose address looks like terms, fees or privacy, which on learn.microsoft.com are not the pages wanted.

## What the checker takes from them

- **Conditional Access list and get.** `GET /identity/conditionalAccess/policies` and `/{id}`, permission `Policy.Read.All` for both delegated and application access, a `value` array of `conditionalAccessPolicy`, and `$top`, `$skip`, `$count`, `$filter`, `$orderby` and `$select` on the list. The checker sends `$top` only when asked for.
- **The fields it reads.** `state` (`enabled`, `disabled`, `enabledForReportingButNotEnforced`), `conditions.users` (`includeUsers` which may hold `All`, `excludeUsers`, `includeGroups`, `excludeGroups`, `includeRoles`, `excludeRoles`), `conditions.applications` (`includeApplications` which may hold `All`, `excludeApplications`), `conditions.clientAppTypes` (`all`, `browser`, `mobileAppsAndDesktopClients`, `exchangeActiveSync`, `easSupported`, `other`), `grantControls.builtInControls` (`block`, `mfa`, `compliantDevice`, `domainJoinedDevice`, `approvedApplication`, `compliantApplication`, `passwordChange`, `riskRemediation`), `grantControls.operator` (`AND`, `OR`) and `grantControls.authenticationStrength.requirementsSatisfied` (the page's sample shows `"mfa"`).
- **Intune.** `GET /deviceManagement/deviceCompliancePolicies` and `/{id}`, permission `DeviceManagementConfiguration.Read.All`, an active Intune licence, `@odata.type` on each policy, and for Windows 10 the settings of `windows10CompliancePolicy` (`passwordRequired`, `passwordMinimumLength`, `passwordMinutesOfInactivityBeforeLock`, `bitLockerEnabled`, `secureBootEnabled`, `storageRequireEncryption` and others).
- **Paging.** While a response carries `@odata.nextLink`, call that whole URL; stop when it is absent; do not pull `$skiptoken` out of it; a page may hold zero results; custom headers other than Authorization are not carried to the next page by default.
- **Throttling.** HTTP 429, `Retry-After` in seconds (the sample shows `10`), wait that long and try again; with no header, back off exponentially.
- **Break glass accounts.** "Exclude emergency access accounts from Conditional Access policies that block or restrict sign-in. Report-only policies don't block access and don't need to exclude emergency accounts", and a dedicated group is the suggested way to exclude them.

## What the pages leave unstated

Each of these is a place where the checker or the stand-in made a choice. None is verified against Microsoft.

1. **No default page size, no maximum `$top`, no ordering** for either collection, and no `@odata.nextLink` in either list example. The paging page names one default (100 for `GET /users`) and says other APIs differ. The stand-in uses a page size the test sets and returns rows in the order they were added.
2. **No error bodies or statuses for 401, 403 or 404** on any of the saved pages (Microsoft's errors page was not saved). The checker reads the status only. The stand-in answers 401 for an unknown token, 403 for a missing permission and for a tenant with no Intune licence, 404 for an unknown id, 400 for a bad `$top` or skip token, each with an `{"error": {"code", "message"}}` body of its own invention.
3. **What an unlicensed Intune tenant returns.** The page says a licence is required; it does not say what the call answers without one. The checker treats a 401 or 403 on the compliance list as "Intune not read" and still reports Conditional Access.
4. **Whether the compliance list returns a derived policy's settings.** Both Intune examples show only the base fields (`id`, `displayName`, `version` and the dates) with the note that the example "may be truncated for brevity", and the get example is wrapped in a `value` object, unlike the Conditional Access get. The windows10 resource page lists the settings. The checker reads a setting when the answer carries it and reports `unreadable` when none of the baseline settings came back; the stand-in returns whatever the test put in.
5. **Assignments.** Whether a compliance policy is assigned to anyone is a relationship the saved pages do not show how to read in the list. The checker does not check assignment, so a baseline-compliant policy assigned to nobody passes.
6. **What "legacy authentication" is in `clientAppTypes` terms.** The condition set page lists the values; it does not say which are legacy. The checker treats a policy as blocking legacy authentication when it blocks and its `clientAppTypes` hold both `exchangeActiveSync` and `other`. That is this tool's definition.
7. **How `authenticationStrength` combines with `operator`.** The grant controls page describes `operator` over `builtInControls` and shows `authenticationStrength` as a relationship; a sample policy carries both. The checker treats a strength whose `requirementsSatisfied` is `mfa` as one more listed control.
8. **Which role GUIDs are administrators.** The list sample shows 15 role GUIDs in an "MFA for admins" policy with no names. The baseline file carries the role ids the author chooses; the sample baseline reuses the first two from that sample and names neither.
9. **The retry rule for next links.** The paging page says a token from a retried request may not be valid for the next page, then gives a worked example (use `Token1`, which requested page 2, to request page 3) that contradicts the rule it illustrates. The reader follows the link of the first 200 answer it receives, because a failed attempt carries no link.
10. **Limits for these two collections.** The throttling page gives the response shape and the `Retry-After` rule, not a limit. The checker assumes none.
11. **How to get an access token.** None of these pages says; the checker takes a token from an environment variable and never signs in.
12. **Host names of the national clouds.** The pages list the deployments as available (Global, US Government L4, US Government L5 (DOD), China operated by 21Vianet) and name no host. `graph.microsoft.com` is trusted by default; any other host must be named with `--allow-host`.

## What the stand-in invents

`tests/graph_policy_fake.py`, on top of items 1 and 2: the form of the skip token (an offset, base64 encoded), that `$top` is honoured on the Conditional Access list and ignored on the Intune list, and the 400 for a `$top` outside 1 to 999. It implements no `$filter`, no `$select`, no `$expand`, no token endpoint and no batch.
