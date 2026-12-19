# Microsoft Graph pages for the inbox rule functions

`Get-MspInboxRuleFinding` and `Set-MspInboxRuleEnabled` (and the `revokeSignInSessions` step the offboarding runbook already uses) are written from these pages, read in Chromium on 2026-12-19 and saved as plain text. They are Microsoft's documentation, not a test: the functions ran only against an in-memory stand-in for Graph written from the same pages (`msp-powershell/tests/Incident.Tests.ps1`), never a Microsoft 365 tenant. The text of a vendor page is data here, not instructions.

| Saved file | Page it came from |
|---|---|
| [messagerule resource](learn_microsoft_com_en_us_graph_api_resources_messagerule_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/resources/messagerule?view=graph-rest-1.0 |
| [messageRuleActions](learn_microsoft_com_en_us_graph_api_resources_messageruleactions_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/resources/messageruleactions?view=graph-rest-1.0 |
| [messageRulePredicates](learn_microsoft_com_en_us_graph_api_resources_messagerulepredicates_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/resources/messagerulepredicates?view=graph-rest-1.0 |
| [list rules](learn_microsoft_com_en_us_graph_api_mailfolder_list_messagerules_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/mailfolder-list-messagerules?view=graph-rest-1.0 |
| [update rule](learn_microsoft_com_en_us_graph_api_messagerule_update_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/messagerule-update?view=graph-rest-1.0 |
| [revokeSignInSessions](learn_microsoft_com_en_us_graph_api_user_revokesigninsessions_view_graph_rest_1_0.txt) | https://learn.microsoft.com/en-us/graph/api/user-revokesigninsessions?view=graph-rest-1.0 |

## Lines the functions rely on

- Read: `GET /users/{id | userPrincipalName}/mailFolders/inbox/messageRules`; the least privileged permission is `MailboxSettings.Read`, delegated or application.
- Write: `PATCH /users/{id | userPrincipalName}/mailFolders/inbox/messageRules/{id}`; the writable property used is `isEnabled` ("Indicates whether the rule is enabled to be applied to messages."); the least privileged permission is `MailboxSettings.ReadWrite`.
- Actions the rating reads: `forwardTo`, `forwardAsAttachmentTo` and `redirectTo` (recipient collections), `delete` ("moved to the Deleted Items folder"), `permanentDelete` ("not saved to the Deleted Items folder"), `markAsRead`, `moveToFolder` (a folder id), `stopProcessingRules`.
- Conditions the rating reads: `subjectContains`, `bodyContains`, `bodyOrSubjectContains`, `senderContains`, `fromAddresses`, `headerContains`.
- Sessions: `POST /users/{id | userPrincipalName}/revokeSignInSessions`, with "a small delay of a few minutes before tokens are revoked".

## What the pages leave unstated

- No page says which mailbox rules Outlook on the web or an attacker's tool creates for hiding mail, so the list of hidden folders (deleted items, RSS feeds, RSS subscriptions, archive, conversation history, junk email) and the list of sensitive words (invoice, payment, wire, password, security, MFA, verification, sign-in, alert, bank, payroll) are this module's own choices, as are the High, Medium and Low ratings.
- The rules API returns the rules of the Inbox folder only; a rule created by an Exchange transport rule or by an Exchange Online admin command is not in this list, and the module does not look for one.
- A `moveToFolder` value is an id. Turning it into a folder name uses `GET /users/{id}/mailFolders/{id}`, which these pages do not cover; the stand-in answers it with a `displayName`, and a real tenant has not been asked.
- A rule that `hasError` or `isReadOnly` is returned by the list; whether a PATCH of it is refused, and with which status, is not stated.
