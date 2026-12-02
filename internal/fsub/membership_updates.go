package fsub

import (
	"sync"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

const membershipUpdateWindow = time.Minute

type membershipKey struct {
	channelID int64
	userID    int64
}

type membershipUpdate struct {
	updateID int64
	joined   bool
}

var recentMembershipUpdates sync.Map

// RecordMembershipUpdate guards against a stale positive lookup immediately
// after Telegram reports that someone left. Rejoins clear that denial, but
// delivery still requires a positive live lookup.
func RecordMembershipUpdate(updateID int64, event *gotgbot.ChatMemberUpdated) {
	if event == nil || event.NewChatMember == nil {
		return
	}
	windowLeft := time.Until(time.Unix(event.Date, 0).Add(membershipUpdateWindow))
	if windowLeft <= 0 || windowLeft > membershipUpdateWindow {
		return
	}
	key := membershipKey{event.Chat.Id, event.NewChatMember.GetUser().Id}
	current := membershipUpdate{updateID, isJoined(event.NewChatMember)}
	for {
		previous, exists := recentMembershipUpdates.LoadOrStore(key, current)
		if !exists {
			break
		}
		if previous.(membershipUpdate).updateID >= updateID {
			return
		}
		if recentMembershipUpdates.CompareAndSwap(key, previous, current) {
			break
		}
	}
	time.AfterFunc(windowLeft, func() {
		recentMembershipUpdates.CompareAndDelete(key, current)
	})
}
