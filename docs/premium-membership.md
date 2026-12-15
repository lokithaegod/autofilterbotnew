# Premium membership

The premium source is the private Telegram channel `-1001639304104`.
Give the bot access to read and index posts in the channel. Subscribers
receive premium files through the bot's private chat. The source channel
stays private and the bot does not manage its membership.

Subscribers open `/premium` and use **Request Premium**. The bot records the
transaction reference after payment and sends it to configured admins for
review. Verify the payment independently before tapping **Approve 30 Days**.
**Decline** closes the request. A recorded reference can only be approved once.

Admins can issue single-use codes in the bot's private chat:

- `/premiumcodes 20` generates 20 shareable codes. The command accepts a count from 1 to 50.
- `/premiumcode Codemux20` generates one shareable code with that label.
- `/premiumcode <Telegram user ID>` generates one code tied to that account.

The bot returns each full `/redeem <code>` command in monospace. Send one
command privately to each subscriber. A successful redemption adds 30 days.
Renewals extend the current expiry.

Use `PREMIUM_REQUEST_PHOTO` and `PREMIUM_APPROVED_PHOTO` for the request and
activation photo banners. Set each value to a Telegram photo file ID valid for
this bot. The cards fall back to text if no photo is configured.

New premium uploads go to a dedicated catalog. Admins can use `/index` with
the original premium-channel post links to import history. Search shows matching premium files above free results. The buttons are
locked in group chats and for private users without active premium. Tapping
a locked file opens the bot privately and shows donation details plus a link
to retry that file after manual approval.
Premium results use the normal page size and appear before free pages. Search a specific title,
season, or episode to narrow a larger result set.

Before release, verify a current subscriber can redeem or be approved and
open a premium result. Check that a free or expired account can see
locked results and gets donation details when opening a premium download link.
