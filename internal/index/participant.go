package index

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/amarnathcjd/gogram/telegram"
)

// LookupChannelParticipant queries Telegram directly for a one-off diagnostic.
func LookupChannelParticipant(ctx context.Context, botToken string, channelID, userID int64) (string, error) {
	appID, appHash := DefaultAppID, DefaultAppHash
	if id, err := strconv.ParseInt(os.Getenv("APP_ID"), 10, 32); err == nil && os.Getenv("APP_HASH") != "" {
		appID, appHash = int(id), os.Getenv("APP_HASH")
	}
	client, err := telegram.NewClient(telegram.ClientConfig{
		DataCenter: 5, AppID: int32(appID), AppHash: appHash, NoUpdates: true,
		MemorySession: true, LogLevel: telegram.LogError, DisableCache: true,
	})
	if err != nil {
		return "", fmt.Errorf("could not initialize the direct Telegram client")
	}
	defer client.Disconnect()
	if err := indexLogin.login(ctx, time.Now, func() error { return client.LoginBot(botToken) }); err != nil {
		if cooldown, ok := err.(loginCooldown); ok {
			return "", cooldown
		}
		return "", fmt.Errorf("direct Telegram login failed")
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
	result, err := client.ChannelsGetParticipant(channel, &telegram.InputPeerUser{UserID: userID, AccessHash: user.AccessHash})
	if err != nil {
		if strings.Contains(err.Error(), "USER_NOT_PARTICIPANT") {
			return "left", nil
		}
		return "", fmt.Errorf("direct Telegram membership lookup failed")
	}
	switch member := result.Participant.(type) {
	case *telegram.ChannelParticipantObj, *telegram.ChannelParticipantSelf, *telegram.ChannelParticipantAdmin, *telegram.ChannelParticipantCreator:
		return "member", nil
	case *telegram.ChannelParticipantLeft:
		return "left", nil
	case *telegram.ChannelParticipantBanned:
		return fmt.Sprintf("restricted (left: %t)", member.Left), nil
	default:
		return "", fmt.Errorf("direct Telegram returned an unrecognized membership status")
	}
}
