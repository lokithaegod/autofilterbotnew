# Premium membership

The premium source is the private Telegram channel `-1001639304104`.
Give the bot access to read and index posts in the channel. Subscribers
receive premium files through the bot's private chat. The source channel
stays private and the bot does not manage its membership.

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
Premium results use the normal page size and appear before free pages. Search a specific title,
season, or episode to narrow a larger result set.

Before release, verify a current subscriber can redeem or be approved and
open a premium result. Check that a free or expired account cannot see
premium results or use a copied premium download link.
