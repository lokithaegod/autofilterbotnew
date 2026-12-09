package index

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/amarnathcjd/gogram"
	"github.com/amarnathcjd/gogram/telegram"
)

var participantSession struct {
	sync.Mutex
	client     *telegram.Client
	retryAfter time.Time
}

func participantClient(ctx context.Context, botToken string) (*telegram.Client, error) {
	participantSession.Lock()
	defer participantSession.Unlock()
	if client := participantSession.client; client != nil && client.IsConnected() {
		return client, nil
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if time.Now().Before(participantSession.retryAfter) {
		return nil, fmt.Errorf("direct Telegram login is cooling down")
	}
	participantSession.retryAfter = time.Now().Add(time.Minute)

	appID, appHash := DefaultAppID, DefaultAppHash
	if id, err := strconv.ParseInt(os.Getenv("APP_ID"), 10, 32); err == nil && os.Getenv("APP_HASH") != "" {
		appID, appHash = int(id), os.Getenv("APP_HASH")
	}
	client, err := telegram.NewClient(telegram.ClientConfig{
		DataCenter: 5, AppID: int32(appID), AppHash: appHash, NoUpdates: true,
		MemorySession: true, LogLevel: telegram.LogError, DisableCache: true,
	})
	if err != nil {
		return nil, fmt.Errorf("could not initialize the direct Telegram client")
	}
	if err := indexLogin.login(ctx, time.Now, func() error { return client.LoginBot(botToken) }); err != nil {
		_ = client.Disconnect()
		if cooldown, ok := err.(loginCooldown); ok {
			participantSession.retryAfter = cooldown.until
			return nil, cooldown
		}
		return nil, fmt.Errorf("direct Telegram login failed")
	}
	if old := participantSession.client; old != nil {
		_ = old.Disconnect()
	}
	participantSession.client = client
	return client, nil
}

// LookupChannelParticipant reads current membership using a shared authenticated session.
func LookupChannelParticipant(ctx context.Context, botToken string, channelID, userID int64) (string, error) {
	client, err := participantClient(ctx, botToken)
	if err != nil {
		return "", err
	}
	channel, err := getChat(client, channelID)
	if err != nil {
		return "", fmt.Errorf("direct Telegram client could not resolve the channel")
	}
	users, err := client.UsersGetUsers([]telegram.InputUser{&telegram.InputUserObj{UserID: userID}})
	if err != nil || len(users) != 1 {
		return "", fmt.Errorf("direct Telegram client could not resolve the account")
	}
	user, ok := users[0].(*telegram.UserObj)
	if !ok || user.ID != userID {
		return "", fmt.Errorf("direct Telegram client could not resolve the account")
	}
	response, err := client.MakeRequestCtx(ctx, &telegram.ChannelsGetParticipantParams{
		Channel:     channel,
		Participant: &telegram.InputPeerUser{UserID: userID, AccessHash: user.AccessHash},
	})
	if err != nil {
		if strings.Contains(err.Error(), "USER_NOT_PARTICIPANT") {
			return "left", nil
		}
		return "", fmt.Errorf("direct Telegram membership lookup failed")
	}
	result, ok := response.(*telegram.ChannelsChannelParticipant)
	if !ok || result == nil {
		return "", fmt.Errorf("direct Telegram returned an invalid membership response")
	}
	switch member := result.Participant.(type) {
	case *telegram.ChannelParticipantObj, *telegram.ChannelParticipantSelf, *telegram.ChannelParticipantAdmin, *telegram.ChannelParticipantCreator:
		return "member", nil
	case *telegram.ChannelParticipantLeft:
		return "left", nil
	case *telegram.ChannelParticipantBanned:
		if !member.Left && member.BannedRights != nil && !member.BannedRights.ViewMessages {
			return "restricted (is_member: true)", nil
		}
		return "kicked", nil
	default:
		return "", fmt.Errorf("direct Telegram returned an unrecognized membership status")
	}
}

// DeleteSourceChannelPost uses MTProto for older posts the Bot API cannot delete.
func DeleteSourceChannelPost(ctx context.Context, botToken string, channelID int64, messageID int32) error {
	client, err := participantClient(ctx, botToken)
	if err != nil {
		return err
	}
	channel, err := getChat(client, channelID)
	if err != nil {
		return fmt.Errorf("could not resolve the source channel for deletion")
	}
	response, err := client.MakeRequestCtx(ctx, &telegram.ChannelsDeleteMessagesParams{
		Channel: channel, ID: []int32{messageID},
	})
	if err != nil {
		var rpcErr *gogram.ErrResponseCode
		if errors.As(err, &rpcErr) {
			switch rpcErr.Message {
			case "CHAT_ADMIN_REQUIRED":
				return fmt.Errorf("Telegram requires the bot to have Delete Messages permission in the source channel")
			case "MESSAGE_DELETE_FORBIDDEN":
				return fmt.Errorf("Telegram forbids the bot from deleting this source post")
			case "MESSAGE_ID_INVALID":
				return fmt.Errorf("Telegram rejected the source post ID. Check whether the original post still exists")
			case "CHANNEL_PRIVATE", "CHANNEL_INVALID":
				return fmt.Errorf("Telegram rejected the source channel. Check that the bot is an admin there")
			default:
				return fmt.Errorf("Telegram rejected the direct deletion request with RPC code %d", rpcErr.Code)
			}
		}
		if errors.Is(err, context.DeadlineExceeded) || errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return fmt.Errorf("the direct Telegram deletion request timed out. Check whether the original post still exists before retrying")
		}
		return fmt.Errorf("Telegram did not confirm deletion through the direct API")
	}
	if result, ok := response.(*telegram.MessagesAffectedMessages); !ok || result == nil {
		return fmt.Errorf("invalid Telegram deletion response")
	}
	return nil
}
