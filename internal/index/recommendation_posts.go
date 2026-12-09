package index

import (
	"context"
	"fmt"

	"github.com/amarnathcjd/gogram/telegram"
)

// VisitChannelPosts visits IDs in ascending order, including posts
// older than the Bot API update queue. A missing ID has a nil post.
func VisitChannelPosts(ctx context.Context, token string, channelID int64, first, last int32, visit func(int32, *telegram.MessageObj) error) error {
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
			if err := ctx.Err(); err != nil {
				return err
			}
			if err := visit(int32(id), posts[int32(id)]); err != nil {
				return err
			}
		}
	}
	return nil
}
