# Premium membership

The premium source is the private Telegram channel `-1001639304104`.
Give the bot channel administrator rights to manage join requests, create
invite links, and remove expired subscribers. Review any existing invite links
and memberships before enabling access for paying subscribers.

Subscribers open `/premium` and use **Request Premium**. The bot records the
transaction reference after payment and sends it to configured admins for
review. Verify the payment independently before tapping **Approve 30 Days**.
**Decline** closes the request. A recorded reference can only be approved once.

An admin can also issue a single-use code with
`/premiumcode <Telegram user ID>`. The subscriber uses `/redeem <code>`.
Both forms of approval add 30 days. Renewals extend the current expiry.

Use `PREMIUM_REQUEST_PHOTO` and `PREMIUM_APPROVED_PHOTO` for the request and
activation photo banners. Set each value to a Telegram photo file ID valid for
this bot. The cards fall back to text if no photo is configured.

New premium uploads go to a dedicated catalog. Admins can use `/index` with
the original premium-channel post links to import history. Private search
shows matching premium files above free results when membership is active.
The first ten premium results are shown per search. Search a specific title,
season, or episode to narrow a larger result set.

Before release, verify a current subscriber can redeem or be approved, open
a premium result, and join the private channel. Check that a free test
account cannot see premium results, use a copied premium link, or join the
channel. Verify expiry removes a member admitted by the bot. Existing channel
members admitted outside this flow require separate channel administration.
