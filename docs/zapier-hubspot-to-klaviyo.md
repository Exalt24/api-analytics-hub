# HubSpot leads into Klaviyo through Zapier

Run on 30 December 2026 with a HubSpot developer test account, Zapier and the Klaviyo account described in [Klaviyo on a test account](klaviyo-test-account.md). The test contact uses my own address.

## The Zap

| Step | App | Setting |
|---|---|---|
| 1 | HubSpot | New Contact, checked by polling |
| 2 | Klaviyo | Create Or Update Profile, with email, first name and last name taken from step 1, and no list chosen |

## One run

I published the Zap, then created one contact in HubSpot. Times are GMT+8.

| Event | Time |
|---|---|
| Contact created in HubSpot | 11:38:05 |
| Zap run, marked Successful | 11:39:45 |
| Profile created in Klaviyo, read back through Klaviyo's API | 11:39:47 |

![Zap run showing one contact found and one profile sent](klaviyo/05-zapier-run.png)

![The new profile in Klaviyo](klaviyo/06-zapier-profile.png)

## Checking that a lead arrived

1. Zap history shows the run as Successful, with one contact found and one profile sent.
2. Klaviyo has a profile under the same address with the same first and last name.
3. The profile's email consent reads Never subscribed. With no list chosen, the Zap stores the person without opting them in, so a flow that starts when someone joins a list does not run for them. Choosing a list on step 2 adds them under that list's opt-in setting, which suits leads who agreed to email.

## The Zapier plan it needs

This two-step Zap needs no paid Zapier plan.

- Zapier's [marketing automation list](https://zapier.com/apps/categories/marketing-automation) puts no "Premium" label on HubSpot or Klaviyo, and does put one on Marketo.
- The [pricing page](https://zapier.com/pricing) lists "Two-step Zaps" and 100 tasks a month on Free. "Multi-step Zaps" come with Professional, so a second action would need it.
- The [Klaviyo app page](https://zapier.com/apps/klaviyo/integrations) says "Zapier checks for new data every 15 min on the Free plan". My run was during the Professional trial, where the trigger showed 2 minutes.
