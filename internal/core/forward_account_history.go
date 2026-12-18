package core

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/amarnathcjd/gogram/telegram"
)

const accountRequestTimeout = 25 * time.Second

func accountRequest(ctx context.Context, client *telegram.Client, req interface{ CRC() uint32 }) (any, error) {
	request, cancel := context.WithTimeout(ctx, accountRequestTimeout)
	defer cancel()
	return client.MakeRequestCtx(request, req)
}

// accountDialogs caches access hashes for private channels without using the
// library's unbounded dialog pagination or storing account details on disk.
func accountDialogs(ctx context.Context, client *telegram.Client) error {
	for _, folder := range []int32{0, 1} {
		req := &telegram.MessagesGetDialogsParams{OffsetPeer: &telegram.InputPeerEmpty{}, Limit: 100, FolderID: folder}
		for {
			result, err := accountRequest(ctx, client, req)
			if err != nil {
				return err
			}
			var dialogs []telegram.Dialog
			var messages []telegram.Message
			switch page := result.(type) {
			case *telegram.MessagesDialogsObj:
				client.Cache.UpdatePeersToCache(page.Users, page.Chats)
				dialogs, messages = page.Dialogs, page.Messages
			case *telegram.MessagesDialogsSlice:
				client.Cache.UpdatePeersToCache(page.Users, page.Chats)
				dialogs, messages = page.Dialogs, page.Messages
			default:
				return fmt.Errorf("unexpected Telegram dialog response")
			}
			if len(dialogs) < int(req.Limit) {
				break
			}
			last, ok := dialogs[len(dialogs)-1].(*telegram.DialogObj)
			if !ok {
				return fmt.Errorf("could not page Telegram dialogs")
			}
			peer, err := client.ResolvePeer(last.Peer)
			if err != nil {
				return err
			}
			var date int32
			for _, item := range messages {
				switch msg := item.(type) {
				case *telegram.MessageObj:
					if msg.ID == last.TopMessage && client.GetPeerID(msg.PeerID) == client.GetPeerID(last.Peer) {
						date = msg.Date
					}
				case *telegram.MessageService:
					if msg.ID == last.TopMessage && client.GetPeerID(msg.PeerID) == client.GetPeerID(last.Peer) {
						date = msg.Date
					}
				}
				if date != 0 {
					break
				}
			}
			if date == 0 || req.OffsetID == last.TopMessage && req.OffsetDate == date && client.GetPeerID(req.OffsetPeer) == client.GetPeerID(peer) {
				return fmt.Errorf("Telegram dialog cursor did not advance")
			}
			req.OffsetID, req.OffsetDate, req.OffsetPeer = last.TopMessage, date, peer
		}
	}
	return nil
}

type accountPostKey struct {
	kind byte
	id   int64
	text [32]byte
}

func accountContentKey(post *telegram.MessageObj) (accountPostKey, bool) {
	switch media := post.Media.(type) {
	case *telegram.MessageMediaDocument:
		if doc, ok := media.Document.(*telegram.DocumentObj); ok {
			return accountPostKey{kind: 'd', id: doc.ID}, true
		}
	case *telegram.MessageMediaPhoto:
		if photo, ok := media.Photo.(*telegram.PhotoObj); ok {
			return accountPostKey{kind: 'p', id: photo.ID}, true
		}
	case nil, *telegram.MessageMediaEmpty, *telegram.MessageMediaWebPage:
		if strings.TrimSpace(post.Message) != "" {
			return accountPostKey{kind: 't', text: sha256.Sum256([]byte(strings.TrimSpace(post.Message)))}, true
		}
	}
	return accountPostKey{}, false
}

func accountHistoryMessages(value any) ([]telegram.Message, error) {
	switch page := value.(type) {
	case *telegram.MessagesChannelMessages:
		return page.Messages, nil
	case *telegram.MessagesMessagesObj:
		return page.Messages, nil
	case *telegram.MessagesMessagesSlice:
		return page.Messages, nil
	default:
		return nil, fmt.Errorf("unexpected Telegram history response")
	}
}

func accountDestinationKeys(ctx context.Context, client *telegram.Client, destination, source *telegram.InputPeerChannel) (map[accountPostKey]struct{}, map[int32]struct{}, error) {
	keys := map[accountPostKey]struct{}{}
	forwarded := map[int32]struct{}{}
	var offset int32
	for {
		result, err := accountRequest(ctx, client, &telegram.MessagesGetHistoryParams{Peer: destination, OffsetID: offset, Limit: 100})
		if err != nil {
			return nil, nil, err
		}
		page, err := accountHistoryMessages(result)
		if err != nil {
			return nil, nil, err
		}
		if len(page) == 0 {
			return keys, forwarded, nil
		}
		next := offset
		for _, item := range page {
			var id int32
			switch post := item.(type) {
			case *telegram.MessageObj:
				id = post.ID
				if key, ok := accountContentKey(post); ok {
					keys[key] = struct{}{}
				}
				if post.FwdFrom != nil {
					if origin, ok := post.FwdFrom.FromID.(*telegram.PeerChannel); ok && origin.ChannelID == source.ChannelID {
						forwarded[post.FwdFrom.ChannelPost] = struct{}{}
					}
				}
			case *telegram.MessageService:
				id = post.ID
			case *telegram.MessageEmpty:
				id = post.ID
			}
			if id > 0 && (next == 0 || id < next) {
				next = id
			}
		}
		if next == 0 || next == offset {
			return nil, nil, fmt.Errorf("Telegram history cursor did not advance")
		}
		offset = next
	}
}

func accountCopyOne(ctx context.Context, client *telegram.Client, source, destination *telegram.InputPeerChannel, id int32, reply func(string) error) error {
	sent, err := accountSend(ctx, client, source, destination, []int32{id})
	if err != nil {
		return reply(accountSendError(err))
	}
	return reply(fmt.Sprintf("Telegram confirmed %d forwarded post(s).", sent))
}

func accountCopyHistory(ctx context.Context, client *telegram.Client, source, destination *telegram.InputPeerChannel, first, last int32, reply func(string) error) error {
	keys, forwarded, err := accountDestinationKeys(ctx, client, destination, source)
	if err != nil {
		return reply("Destination scan stopped before any posts were forwarded. Check that your account can read the destination.")
	}
	var sent, skipped, unavailable int64
	for start := int64(first); start <= int64(last); start += 50 {
		end := min(start+49, int64(last))
		if ctx.Err() != nil {
			return reply(fmt.Sprintf("Stopped after %d forwarded posts. Next source post ID: %d.", sent, start))
		}
		ids := make([]telegram.InputMessage, 0, end-start+1)
		for id := start; id <= end; id++ {
			ids = append(ids, &telegram.InputMessageID{ID: int32(id)})
		}
		raw, err := accountRequest(ctx, client, &telegram.ChannelsGetMessagesParams{
			Channel: &telegram.InputChannelObj{ChannelID: source.ChannelID, AccessHash: source.AccessHash}, ID: ids,
		})
		if err != nil {
			return reply(fmt.Sprintf("Stopped at source post %d after forwarding %d. Telegram did not return the source posts.", start, sent))
		}
		page, err := accountHistoryMessages(raw)
		if err != nil {
			return reply(fmt.Sprintf("Stopped at source post %d after forwarding %d. Telegram returned an unexpected response.", start, sent))
		}
		posts := make([]*telegram.MessageObj, 0, len(page))
		for _, item := range page {
			if post, ok := item.(*telegram.MessageObj); ok && int64(post.ID) >= start && int64(post.ID) <= end {
				posts = append(posts, post)
			}
		}
		slices.SortFunc(posts, func(a, b *telegram.MessageObj) int { return int(a.ID) - int(b.ID) })
		unavailable += end - start + 1 - int64(len(posts))
		selected := make([]int32, 0, len(posts))
		for _, post := range posts {
			if post.Noforwards {
				unavailable++
				continue
			}
			if _, duplicate := forwarded[post.ID]; duplicate {
				skipped++
				continue
			}
			if key, ok := accountContentKey(post); ok {
				if _, duplicate := keys[key]; duplicate {
					skipped++
					continue
				}
				keys[key] = struct{}{}
			}
			selected = append(selected, post.ID)
		}
		if len(selected) == 0 {
			continue
		}
		count, err := accountSend(ctx, client, source, destination, selected)
		sent += int64(count)
		forwardBatch.Lock()
		forwardBatch.copied = sent
		forwardBatch.Unlock()
		if err != nil || count != len(selected) {
			return reply(fmt.Sprintf("Stopped at source post %d after %d confirmed forwards. %s", start, sent, accountSendError(err)))
		}
	}
	return reply(fmt.Sprintf("Finished. Forwarded %d, skipped %d duplicates, and skipped %d unavailable or protected post IDs.", sent, skipped, unavailable))
}

func accountSend(ctx context.Context, client *telegram.Client, source, destination *telegram.InputPeerChannel, ids []int32) (int, error) {
	randomness := make([]byte, 8*len(ids))
	if _, err := rand.Read(randomness); err != nil {
		return 0, err
	}
	randomIDs := make([]int64, len(ids))
	expected := make(map[int64]struct{}, len(ids))
	for i := range ids {
		randomIDs[i] = int64(binary.LittleEndian.Uint64(randomness[8*i:]))
		expected[randomIDs[i]] = struct{}{}
	}
	response, err := accountRequest(ctx, client, &telegram.MessagesForwardMessagesParams{
		FromPeer: source, ToPeer: destination, ID: ids, RandomID: randomIDs, Silent: true,
	})
	if err != nil {
		return 0, err
	}
	var updates []telegram.Update
	switch result := response.(type) {
	case *telegram.UpdatesObj:
		updates = result.Updates
	case *telegram.UpdatesCombined:
		updates = result.Updates
	}
	for _, update := range updates {
		if id, ok := update.(*telegram.UpdateMessageID); ok {
			delete(expected, id.RandomID)
		}
	}
	return len(ids) - len(expected), nil
}

func accountSendError(err error) string {
	if err != nil {
		switch {
		case strings.Contains(err.Error(), "CHAT_FORWARDS_RESTRICTED"):
			return "Telegram has disabled forwarding for these posts."
		case strings.Contains(err.Error(), "CHAT_WRITE_FORBIDDEN"), strings.Contains(err.Error(), "CHAT_ADMIN_REQUIRED"):
			return "The Telegram account needs permission to post in the destination channel."
		case strings.Contains(err.Error(), "FLOOD_WAIT"):
			return "Telegram rate-limited the account. Wait before resuming."
		}
	}
	return "Telegram did not confirm every post. Check the destination before resuming."
}
