package index

import (
	"context"
	"fmt"

	"github.com/amarnathcjd/gogram/telegram"
)

// VisitChannelPosts visits existing posts in ascending ID order, including posts
// older than the Bot API update queue.
func VisitChannelPosts(ctx context.Context, token string, channelID int64, first, last int32, visit func(*telegram.MessageObj) error) error {
	client, err := participantClient(ctx, token)
	if err != nil {
		return err
	}
	channel, err := getChat(client, channelID)
	if err != nil {
		return fmt.Errorf("could not resolve the channel in Telegram")
	}
	for from := int64(first); from <= int64(last); from += 100 {
		to := min(from+99, int64(last))
		ids := make([]telegram.InputMessage, 0, to-from+1)
		for id := from; id <= to; id++ {
			ids = append(ids, &telegram.InputMessageID{ID: int32(id)})
		}
		raw, err := client.MakeRequestCtx(ctx, &telegram.ChannelsGetMessagesParams{Channel: channel, ID: ids})
		if err != nil {
			return fmt.Errorf("Telegram could not read posts %d through %d", from, to)
		}
		history, ok := raw.(telegram.MessagesMessages)
		if !ok {
			return fmt.Errorf("Telegram returned an unexpected post list")
		}
		posts := make(map[int32]*telegram.MessageObj)
		for _, item := range captionHistoryMessages(history) {
			if post, ok := item.(*telegram.MessageObj); ok {
				posts[post.ID] = post
			}
		}
		for id := from; id <= to; id++ {
			if post := posts[int32(id)]; post != nil {
				if err := visit(post); err != nil {
					return err
				}
			}
		}
	}
	return nil
}
