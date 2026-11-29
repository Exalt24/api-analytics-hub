# Microsoft Graph user lifecycle pages

The onboarding and offboarding functions of the PowerShell module (`Invoke-MspUserOnboarding`, `Invoke-MspUserOffboarding` and their undo functions) are written from these pages, read on 2026-11-29 in Chromium (HTTP 200 for every one) and saved as plain text with the site navigation cut and the body unchanged. They are Microsoft's documentation, not a test: the module has never talked to a Microsoft tenant, and the only server it has talked to is `tests/graph_users_fake.py`, which was written from these same pages and cannot catch a misreading of them. The text of a page is data here, not instructions.

The reading tool was run on exactly these addresses and without its link-following option (`--follow`). The paging and throttling pages the module also follows are the ones already saved in [../graph-policy/](../graph-policy/README.md).

| Saved file | Page it came from |
|---|---|
| [create-user.txt](create-user.txt) | https://learn.microsoft.com/en-us/graph/api/user-post-users?view=graph-rest-1.0 |
| [update-user.txt](update-user.txt) | https://learn.microsoft.com/en-us/graph/api/user-update?view=graph-rest-1.0 |
| [get-user.txt](get-user.txt) | https://learn.microsoft.com/en-us/graph/api/user-get?view=graph-rest-1.0 |
| [list-users.txt](list-users.txt) | https://learn.microsoft.com/en-us/graph/api/user-list?view=graph-rest-1.0 |
| [user-resource.txt](user-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/user?view=graph-rest-1.0 |
| [assign-license.txt](assign-license.txt) | https://learn.microsoft.com/en-us/graph/api/user-assignlicense?view=graph-rest-1.0 |
| [revoke-sign-in-sessions.txt](revoke-sign-in-sessions.txt) | https://learn.microsoft.com/en-us/graph/api/user-revokesigninsessions?view=graph-rest-1.0 |
| [group-add-member.txt](group-add-member.txt) | https://learn.microsoft.com/en-us/graph/api/group-post-members?view=graph-rest-1.0 |
| [group-remove-member.txt](group-remove-member.txt) | https://learn.microsoft.com/en-us/graph/api/group-delete-members?view=graph-rest-1.0 |
| [group-resource.txt](group-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/group?view=graph-rest-1.0 |
| [list-member-of.txt](list-member-of.txt) | https://learn.microsoft.com/en-us/graph/api/user-list-memberof?view=graph-rest-1.0 |
| [list-license-details.txt](list-license-details.txt) | https://learn.microsoft.com/en-us/graph/api/user-list-licensedetails?view=graph-rest-1.0 |
| [assign-manager.txt](assign-manager.txt) | https://learn.microsoft.com/en-us/graph/api/user-post-manager?view=graph-rest-1.0 |
| [list-manager.txt](list-manager.txt) | https://learn.microsoft.com/en-us/graph/api/user-list-manager?view=graph-rest-1.0 |
| [list-subscribed-skus.txt](list-subscribed-skus.txt) | https://learn.microsoft.com/en-us/graph/api/subscribedsku-list?view=graph-rest-1.0 |
| [subscribed-sku-resource.txt](subscribed-sku-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/subscribedsku?view=graph-rest-1.0 |
| [assigned-license-resource.txt](assigned-license-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/assignedlicense?view=graph-rest-1.0 |
| [license-details-resource.txt](license-details-resource.txt) | https://learn.microsoft.com/en-us/graph/api/resources/licensedetails?view=graph-rest-1.0 |
| [get-mailbox-settings.txt](get-mailbox-settings.txt) | https://learn.microsoft.com/en-us/graph/api/user-get-mailboxsettings?view=graph-rest-1.0 |

## What the module takes from them

- **Create.** `POST /users`, permission `User.Create` (least privileged), 201 with the user. Required properties: `accountEnabled`, `displayName`, `mailNickname`, `passwordProfile` and `userPrincipalName`, whose domain "must be present in the tenant's collection of verified domains". Any other writable property may be added, so the module sends `usageLocation` with the create.
- **Default properties.** "By default, only a limited set of properties are returned (businessPhones, displayName, givenName, id, jobTitle, mail, mobilePhone, officeLocation, preferredLanguage, surname, userPrincipalName)". The user resource page marks `accountEnabled`, `assignedLicenses`, `licenseAssignmentStates` and `signInSessionsValidFromDateTime` "Requires $select to retrieve", so every read of those sends `$select`, and a plain read would show the account as not enabled. A missing user is 404.
- **Licences.** `POST /users/{id}/assignLicense` with `addLicenses` (each `skuId` and `disabledPlans`) and `removeLicenses` ("Required. Can be an empty collection"), 200 with the user, permission `LicenseAssignment.ReadWrite.All`. `usageLocation` is "Required for users that are assigned licenses". `assignedLicenses` "includes inherited (group-based) licenses ... doesn't differentiate between directly assigned and inherited licenses", and `licenseAssignmentStates` does. `GET /subscribedSkus` gives `skuId`, `skuPartNumber`, `appliesTo` ("Only SKUs with target class User are assignable"), `capabilityStatus`, `consumedUnits` and `prepaidUnits.enabled`, which is how the module looks for a free unit.
- **Sign in.** `PATCH /users/{id}` with `accountEnabled`, 204, permission combination `User.EnableDisableAccount.All` plus `User.Read.All`. `POST /users/{id}/revokeSignInSessions` resets `signInSessionsValidFromDateTime`, permission `User.RevokeSessions.All`, "a 2xx series response code" (the example is 200 with `"value": true`), with "a small delay of a few minutes before tokens are revoked".
- **Groups.** `POST /groups/{id}/members/$ref` with `@odata.id` (204; 400 when the object is already a member) and `DELETE /groups/{id}/members/{id}/$ref` (204); "You can't remove a member from groups with dynamic memberships"; the page warns that without `/$ref` the member object itself is deleted from Entra ID too when the app may manage that object type, so the module always sends `/$ref`. The group resource says `groupTypes` containing `DynamicMembership` means dynamic membership and is "Returned by default". `GET /users/{id}/memberOf` (and `/memberOf/microsoft.graph.group`, with `$select`) lists the groups.
- **Manager.** `PUT /users/{id}/manager/$ref` with `@odata.id` (204) and `GET /users/{id}/manager`.
- **Mailbox.** Only a read: `GET /users/{id}/mailboxSettings` (200 with the settings), permission `MailboxSettings.Read`.
- **Paging and throttling.** The list default page is 100 and its largest `$top` 999, `$skip` "isn't supported", and the paging and throttling pages already saved apply.

## What the pages leave unstated

Each of these is a place where the module or the stand-in made a choice. None is verified against Microsoft.

1. **Every error body and the status of most refusals.** The create page gives no status for a duplicate name or an unverified domain, the licence page none for no free unit, a missing usage location or a licence the user does not hold directly, the group pages one only for "already a member" (400) and none for a dynamic group, an unknown group or a non member, and the manager and mailbox pages none for "no manager" or "no mailbox". The stand-in answers 400 for a bad body, 403 for a missing permission and 404 for an unknown object, each with an `{"error": {"code", "message"}}` body of its own invention. The module reads the status only and quotes no body.
2. **How to convert or hold a mailbox.** Nothing saved says how. Converting a mailbox to a shared one is an Exchange Online operation, not a page the module has, so offboarding does not do it and says so in `NotDone`. Creating a mailbox is done by Exchange when a licence with an Exchange plan is assigned; the saved pages do not say how long it takes, which is why the report re-reads up to `verifyAttempts` times.
3. **How to clear a manager.** The pages show how to assign one and not how to remove one, so offboarding leaves the manager and undoing an onboarding cannot remove it.
4. **How quickly a group's licences reach its members.** The group page lists `licenseProcessingState` with `QueuedForProcessing`, `ProcessingInProgress` and `ProcessingComplete`, so inheritance is asynchronous. The stand-in applies it at once. The module retries the read for an inherited licence that has not gone yet and reports `Mismatch` if it still has not after `verifyAttempts` reads.
5. **Whether `assignLicense` may remove an inherited licence.** Not stated. The stand-in refuses, and the module removes only the licences `licenseAssignmentStates` shows as direct.
6. **Which permission an application needs for each read.** The pages list least privileged permissions per call; `memberOf` for an application needs `Directory.Read.All`, the licence reads `LicenseAssignment.Read.All`, and the module's runbook lists them. Whether a given tenant grants them is the tenant's.
7. **How to get an access token.** None of these pages says; the module takes a token from the caller as a SecureString and never signs in.
8. **The page size of `memberOf` and `subscribedSkus`**, and that `$select=id,displayName,groupTypes` is accepted on the cast `memberOf/microsoft.graph.group` (the page's examples use `$select` there with other properties).
9. **Group ids.** No saved page lists groups, so the rules file names each role's groups by id, and the ids in the sample file are placeholders.
10. **The throttling limits of these routes.** The throttling page gives the response shape and the `Retry-After` rule, not a limit.

## What the stand-in invents

`tests/graph_users_fake.py`, on top of items 1, 4 and 5: that a mailbox exists once the user holds a licence flagged as granting one and appears only after a number of reads a test sets; the form of the skip token (an offset, base64); the order of rows (insertion); that a licence assignment needs a free unit and a known SKU that applies to users; that a duplicate user principal name is refused; and a test knob that answers 204 to a group add and keeps nobody (the pages say a new group can lag), used to prove a completion report trusts what it read back and not what the write answered. It implements no `$filter`, no `$expand`, no batch and no token endpoint.
