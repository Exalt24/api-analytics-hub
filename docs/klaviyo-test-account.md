# Klaviyo on a test account

Run on 30 December 2026 on a free Klaviyo account connected to a Shopify development store. The one subscriber is my own address.

## What was built

| Piece | What it is | How it was made |
|---|---|---|
| List "Snowboard newsletter" | Double opt-in. My profile joined after the confirmation email | Profile upsert and list add from `app/orchestration/klaviyo.py`, consent through a subscribe job |
| Segment "Newsletter members with no order" | On the list, and Placed Order zero times over all time. 1 member | `create_segment` |
| Flow "Newsletter welcome" | Added to the list, then one email built from the welcome template in [shopify-theme-lab](https://github.com/Exalt24/shopify-theme-lab/tree/main/email) | `create_flow`, then set live |
| Campaign "Snowboard newsletter, first issue" | The segment as audience, with subject, sender and template. Saved as a draft and not sent | `create_campaign` and `add_campaign_email` |

![Lists and segments](klaviyo/01-lists-and-segments.png)

![Segment definition](klaviyo/02-segment-definition.png)

![Campaign draft](klaviyo/04-campaign-draft.png)

## Welcome flow numbers

| Delivered | Opened | Clicked | Unsubscribed | Placed order |
|---|---|---|---|---|
| 1 | 1 | 0 | 0 | 0 |

The open is my own.

![Welcome flow with its numbers](klaviyo/03-welcome-flow-numbers.png)

## What the run changed or showed

- Create Campaign is refused without an audience, and the subject and sender sit on a variation of the campaign's message. `create_campaign`, `add_campaign_email` and the stand-in were changed to match.
- The welcome email, sent from Klaviyo's shared sending domain, landed in Gmail's spam folder. A sending domain of the store's own is the next setting to add.
- Clicked shows 0 because on the network used here the click tracking host resolved to another server, and the browser stopped at a certificate error.
