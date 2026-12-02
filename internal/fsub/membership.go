package fsub

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

// IsMember verifies current channel membership with Telegram.
func IsMember(bot *gotgbot.Bot, chatId, userId int64) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return checkMember(ctx, bot, chatId, userId, false)
}

func checkMember(ctx context.Context, bot *gotgbot.Bot, chatId, userId int64, allowRequest bool) (bool, error) {
	member, err := bot.GetChatMemberWithContext(ctx, chatId, userId, nil)
	if err != nil {
		if strings.Contains(strings.ToLower(err.Error()), "user not found") || strings.Contains(strings.ToLower(err.Error()), "user_not_participant") {
			return allowRequest && hasRecentJoinRequest(chatId, userId), nil
		}

		return false, fmt.Errorf("fsub: failed to get chat member: %w", err)
	}

	if member == nil {
		return false, fmt.Errorf("fsub: Telegram returned no membership state")
	}
	if member.GetUser().Id != userId {
		return false, fmt.Errorf("fsub: Telegram returned membership for a different account")
	}
	if allowRequest {
		switch member.(type) {
		case gotgbot.ChatMemberLeft:
			if hasRecentJoinRequest(chatId, userId) {
				return true, nil
			}
		case gotgbot.ChatMemberBanned, gotgbot.ChatMemberOwner, gotgbot.ChatMemberAdministrator, gotgbot.ChatMemberMember:
			recentJoinRequests.Delete(joinRequestKey{chatId, userId})
		}
	}
	return isJoined(member), nil
}

func isJoined(member gotgbot.ChatMember) bool {
	switch m := member.(type) {
	case gotgbot.ChatMemberOwner, gotgbot.ChatMemberAdministrator, gotgbot.ChatMemberMember:
		return true
	case gotgbot.ChatMemberRestricted:
		return m.IsMember
	default:
		return false
	}
}

// missingChannels checks all configured channels under one deadline.
// Results retain configuration order for the join buttons.
func missingChannels(bot *gotgbot.Bot, channels []model.Channel, userID int64) ([]model.Channel, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	type result struct {
		joined bool
		err    error
	}
	results := make([]result, len(channels))
	var checks sync.WaitGroup
	for i, channel := range channels {
		checks.Add(1)
		go func() {
			defer checks.Done()
			metricsMembershipChecks.Add(1)
			joined, err := checkMember(ctx, bot, channel.ID, userID, channel.CreatesJoinRequest)
			results[i] = result{joined, err}
		}()
	}
	checks.Wait()

	var errs []error
	var missing []model.Channel
	for i, result := range results {
		if result.err != nil {
			metricsMembershipErrors.Add(1)
			errs = append(errs, fmt.Errorf("channel %d: %w", channels[i].ID, result.err))
		} else if !result.joined {
			missing = append(missing, channels[i])
		}
	}
	return missing, errors.Join(errs...)
}
