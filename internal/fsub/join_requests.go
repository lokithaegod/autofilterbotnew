package fsub

import (
	"sync"
	"time"
)

const joinRequestLifetime = 15 * time.Minute

type joinRequestKey struct {
	channelID int64
	userID    int64
}

var recentJoinRequests sync.Map

// RememberJoinRequest records a recent request reported by Telegram.
// Telegram's Bot API does not expose whether a user later withdrew it.
func RememberJoinRequest(channelID, userID, timestamp int64) {
	expires := time.Unix(timestamp, 0).Add(joinRequestLifetime)
	remaining := time.Until(expires)
	if remaining <= 0 || remaining > joinRequestLifetime {
		return
	}
	key := joinRequestKey{channelID, userID}
	entry := &expires
	recentJoinRequests.Store(key, entry)
	time.AfterFunc(remaining, func() {
		recentJoinRequests.CompareAndDelete(key, entry)
	})
}

func hasRecentJoinRequest(channelID, userID int64) bool {
	value, found := recentJoinRequests.Load(joinRequestKey{channelID, userID})
	return found && time.Now().Before(*value.(*time.Time))
}
