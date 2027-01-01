# Business Profile posts and review replies

What `app/gbp_content/` and its stand-in (`app/gbp_content/fakes.py`) were written from, what Google's API does not allow, and what nobody has checked. Every page below was loaded in a real browser on 2026-12-25 and saved as text; a quote is copied from the saved page. No Google account, API project or business listing is held, and nothing here has called Google. The businesses and reviews in `examples/` and the tests are made up.

## How to run it

```bash
python scripts/gbp_content.py demo --out out/            # three made up businesses against the stand-in; writes out/calendar.html
python scripts/gbp_content.py plan --db gbp.db --config examples/gbp_content/businesses.json --start 2027-01-04
python scripts/gbp_content.py approve --db gbp.db --by "Your Name" 1 2 3
python scripts/gbp_content.py run --db gbp.db            # publish what is due, then read and answer reviews
python scripts/gbp_content.py queue --db gbp.db          # the reviews waiting for a person, and the notification record
```

`run` is meant to be called on a schedule, once an hour or so. Calling it again is safe.

A token lasts about an hour, so a run on a clock is given what makes one: `GBP_CLIENT_ID`, `GBP_CLIENT_SECRET` and `GBP_REFRESH_TOKEN`, or `GBP_TOKEN_FILE` ([how](TOKEN_SOURCES.md#scripts-on-a-clock)). `GBP_ACCESS_TOKEN` still works for a run by hand.

## The rules it follows

| Step | Rule |
|---|---|
| Draft | A fixed template from the business's own list of offerings, the same text for the same business, date and attempt. A model can be plugged in (`LLMDrafter(complete)`); no key or SDK is needed without one. |
| Duplicates | A post sharing half or more of its word pairs with any post held, for any business, is refused, after business names, towns, numbers, day and month names are taken out. |
| Approval | Only a named person moves a draft to approved. Editing the words returns it to draft. |
| Publish | At the first run on or after the post's date in the business's time zone (no time of day); one day late is allowed, older is marked missed. |
| Once | The claim is saved before the request. A create is never retried blind: a lost answer is settled by listing the profile, and nothing is sent again for 15 minutes. A post already there with the same or very similar words stops the send. |
| Replies | Automatic only for a 4 or 5 star review written in the last 14 days, with no text or plainly positive text, with a named person's consent on record, using the template. |
| Escalation | 1 or 2 stars, or legal, safety, discrimination, privacy or complaint words at any rating: a notification record, and no send without a person. Once escalated, never automatic again. |
| Everything else | Queued with a draft and the reason. |

The local posts calls: https://developers.google.com/my-business/reference/rest/v4/accounts.locations.localPosts (and its `create` and `list` pages) and https://developers.google.com/my-business/content/posts-data. `localPosts.list` takes "Default of 20. The minimum is 1, and maximum page size is 100." The review calls are the client that was already here, `app/support/google_reviews.py` (v4.9 `list` and `updateReply`), with the reply's moderation state added. A newer Reviews API exists in alpha; its migration page says of v4.9 that "no deprecation of these methods is announced at this time."

## What cannot be done through the API

| Limit | Page | What the page says |
|---|---|---|
| No product posts | https://developers.google.com/my-business/content/posts-data | "Note: Product Posts cannot be created using the Google My Business API at this time." |
| Post media by web address only | https://developers.google.com/my-business/reference/rest/v4/accounts.locations.localPosts | "sourceUrl is the only supported data field for a LocalPost MediaItem." |
| Alert posts are restricted | same page | "These types of posts are not always available for authoring." |
| No views or clicks per post | https://developers.google.com/my-business/content/sunset-dates | "accounts.locations.localPosts.reportInsights (Google My Business v4.9) Method None 2022-11-21 2023-02-20" (no replacement; the reference page still lists the method) |
| Nothing at all before Google approves the project | https://developers.google.com/my-business/content/limits | "If your quota limit for the Google Business Profile API is 0, you have not yet been granted access." |
| Approval has conditions | https://developers.google.com/my-business/content/prereqs | "Manage a Google Business Profile that is verified and active for 60+ days." and "Have a website representing the business listed on the GBP." |
| Reviews only for verified locations | https://developers.google.com/my-business/reference/rest/v4/accounts.locations.reviews/updateReply | "This operation is only valid if the specified location is verified." |
| No removing or reporting a review | https://developers.google.com/my-business/reference/rest/v4/accounts.locations.reviews | The methods are `deleteReply` ("Deletes the response to the specified review."), `get`, `list` and `updateReply`. Reporting is in the web interface: "If you believe that a review violates Google's content policies, you can flag it." (https://support.google.com/business/answer/3474050) |
| A reply is not live when the call returns | https://support.google.com/business/answer/3474050 | "Replies usually take up to 10 minutes to review, but sometimes a review can take up to 30 days." |
| `get` does not show that state | https://developers.google.com/my-business/content/review-data | "accounts.locations.reviews.get doesn't currently return the reviewReplyState or policyViolation fields of a review reply." (so `list` is used) |

## Policy that shaped the code

From https://developers.google.com/my-business/content/policies:

- "you must not automate or trigger review replies, Q&As, listing creations, listing edits, or other actions without the user's prior specific and express consent." So an automatic reply needs `auto_reply_consent_by`, a named person, and the default is empty.
- "If you respond to reviews on behalf of your end-client, you must receive their authorization first."
- On stored content: "It must be stored temporarily for no more than 30 calendar days." So the reviewer's name is never stored and the review text and draft are removed after 29 days.
- On stored content: "It cannot be manipulated or aggregated in any way." Whether sorting a review into a queue counts is a question for the project owner to put to Google before real use (UNVERIFIED).
- A tool that changes a client's account must "provide notice to the end-client of the change within 48 hours after the change is made." The action log records every send; sending that notice is **not built**.

Content rules: "To avoid fraud or abuse, we may remove posts with unverified contact information. This includes phone numbers, email addresses, and social media handles." and "Hotels can't create \"offer\" posts" (https://support.google.com/business/answer/7213077). "Repetitive content includes identical or similar content added multiple times by one or more accounts." (the review reply `PolicyViolation` list on the reviews reference page). Google's posting tips ask businesses to avoid "text that adds no value, and auto-generated or distracting content." (https://support.google.com/business/answer/7662907), so a template draft is a starting point to edit, not a finished post.

## Not verified

- Anything against Google: authentication, the request bodies, the error codes, moderation.
- Whether `localPosts.create` can be repeated safely. The page lists no request id or idempotency key, so it is treated as not repeatable.
- How soon a new post appears in `localPosts.list`. If it takes longer than 15 minutes after a lost answer, the post would be sent a second time.
- That a 429 means the create was not processed.
- That Google stores a post's text unchanged. If it alters it, a lost answer is held for a person as "very like" and not adopted.
- The longest post. 1500 characters is this module's cap; the pages read give none.
- Refusing web links in a post, the 0.5 similarity figure, the 15 minute wait, the one day grace and the word lists are this module's choices.
- Automatic replies rotate through five fixed texts. Google's repetitive content rule may treat them as repetition.
- The 14 day limit on automatic replies is this module's choice.
- The word lists are English. They cannot read sarcasm; a comment in another language is queued because it has no listed positive word.
- Whether replying changes a review's `updateTime`; a rewrite is detected from the stars and text instead. "Customers can still change their review after reading your reply."

## What the stand-in invents

The post ids, the page token, the error messages, a new post being `LIVE` at once, a marker word that makes a post `REJECTED`, how late a post appears in the list, and the failures a test scripts after a create was applied. The review routes are the earlier stand-in's (`app/support/fakes.py`).

## Not built

- Moving a post to another date: a missed post stays missed.
- Offer and event posts, photos, buttons (`callToAction`), and Google's own `scheduledTime` and recurring posts: only standard text posts, sent on their date.
- Sending the notification record anywhere. `Store.deliver(now, send)` hands each record to a function and keeps it until that function returns; the command prints them.
- New review notifications over Pub/Sub; reviews are read on each run.
- Signing in. A token is passed in.

## Tests

`python -m pytest tests/test_gbp_content.py -q` runs 110 tests against the stand-in, two of them seeded property tests: 40 worlds of approvals, edits, lost answers, crashes and two runs at once (every approved post on a profile exactly once), and 60 worlds of new, rewritten and hand answered reviews (nothing escalated is ever answered without a person). `python tests/mutation_check_gbp_content.py` breaks 50 guards one at a time and needs every one to turn the tests red; run it in a copy of the repository.
