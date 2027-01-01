package core

import (
	"context"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/amarnathcjd/gogram"
	"github.com/amarnathcjd/gogram/telegram"
)

var errForwardPaused = errors.New("forwarding paused")

const accountRequestTimeout = 25 * time.Second

func accountRequest(ctx context.Context, client *telegram.Client, req interface{ CRC() uint32 }) (any, error) {
	for {
		if err := transferGate(ctx); err != nil {
			return nil, err
		}
		response, err := laneCall(ctx, &telegramLane, func() (any, error) {
			if _, sending := req.(*telegram.MessagesForwardMessagesParams); sending {
				forwardBatch.Lock()
				if forwardBatch.stats.pause != nil {
					forwardBatch.Unlock()
					return nil, errForwardPaused
				}
				err := jobAction(ctx, "send")
				forwardBatch.Unlock()
				if err != nil {
					return nil, err
				}
			}
			request, cancel := context.WithTimeout(ctx, accountRequestTimeout)
			defer cancel()
			return client.MakeRequestCtx(request, req)

		})
		if errors.Is(err, errForwardPaused) {
			continue
		}
		if errors.Is(err, errImportWait) {
			if e := waitForAccountForward(ctx, telegramLane.deadline(ctx), "Telegram FloodWait"); e != nil {
				return nil, e
			}
			continue
		}
		delay, retry := accountFloodDelay(err)
		wait, hasWait := ctx.Value(accountForwardWaitContextKey{}).(accountForwardWaitState)
		if !retry || !hasWait {
			return response, err
		}
		until := time.Now().Add(delay).Truncate(time.Millisecond).Add(time.Millisecond)
		// Persist the full wait even if the operator stops the job just as the RPC returns.
		save, cancel := context.WithTimeout(context.WithoutCancel(ctx), accountRequestTimeout)
		saveErr := _app.DB.SaveAccountForwardWait(save, wait.owner, until)
		cancel()
		if saveErr != nil {
			return nil, fmt.Errorf("could not save Telegram FloodWait checkpoint: %w", saveErr)
		}
		if err := waitForAccountForward(ctx, until, "Telegram FloodWait"); err != nil {
			return nil, err
		}
	}
}

// accountDialogs caches access hashes for private channels without using the
// library's unbounded dialog pagination or storing account details on disk.
func accountDialogs(ctx context.Context, client *telegram.Client, resolved func() bool) error {
	for _, folder := range []int32{0, 1} {
		req := &telegram.MessagesGetDialogsParams{OffsetPeer: &telegram.InputPeerEmpty{}, Limit: 100, FolderID: folder, ExcludePinned: false}
		for {
			result, err := accountRequest(ctx, client, req)
			if err != nil {
				var rpc *gogram.ErrResponseCode
				switch {
				case errors.Is(err, context.Canceled):
					return fmt.Errorf("request canceled")
				case errors.Is(err, context.DeadlineExceeded):
					return fmt.Errorf("Telegram did not respond before the request timed out")
				case errors.As(err, &rpc):
					return fmt.Errorf("Telegram rejected the folder %d request with RPC code %d", folder, rpc.Code)
				default:
					return fmt.Errorf("Telegram did not return the requested dialogs for folder %d", folder)
				}
			}
			var dialogs []telegram.Dialog
			var messages []telegram.Message
			switch page := result.(type) {
			case *telegram.MessagesDialogsObj:
				client.Cache.UpdatePeersToCache(page.Users, page.Chats)
				if resolved() {
					return nil
				}
				// Telegram returned the entire folder.
			case *telegram.MessagesDialogsSlice:
				client.Cache.UpdatePeersToCache(page.Users, page.Chats)
				dialogs, messages = page.Dialogs, page.Messages
				if resolved() {
					return nil
				}
			case *telegram.MessagesDialogsNotModified:
				// No additional dialogs.
			default:
				return fmt.Errorf("unexpected Telegram dialog response")
			}
			if len(dialogs) == 0 {
				break
			}
			if !advanceAccountDialogCursor(client, req, dialogs, messages) {
				break
			}
			req.ExcludePinned = true
		}
	}
	return nil
}

func advanceAccountDialogCursor(client *telegram.Client, req *telegram.MessagesGetDialogsParams, dialogs []telegram.Dialog, messages []telegram.Message) bool {
	for i := len(dialogs) - 1; i >= 0; i-- {
		d, ok := dialogs[i].(*telegram.DialogObj)
		if !ok || d.Pinned {
			continue
		}
		for _, item := range messages {
			var id, date int32
			var peer telegram.Peer
			switch msg := item.(type) {
			case *telegram.MessageObj:
				id, date, peer = msg.ID, msg.Date, msg.PeerID
			case *telegram.MessageService:
				id, date, peer = msg.ID, msg.Date, msg.PeerID
			}
			if id != d.TopMessage || date == 0 || peer == nil || fmt.Sprintf("%T", peer) != fmt.Sprintf("%T", d.Peer) || client.GetPeerID(peer) != client.GetPeerID(d.Peer) {
				continue
			}
			input, err := client.ResolvePeer(d.Peer)
			if err != nil {
				continue
			}
			if req.OffsetID == id && req.OffsetDate == date && client.GetPeerID(req.OffsetPeer) == client.GetPeerID(input) {
				return false
			}
			req.OffsetPeer, req.OffsetID, req.OffsetDate = input, id, date
			return true
		}
	}
	return false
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

// Retry only idempotent history reads. Never turn a failed read into an
// empty page or retry a send without checking its confirmation.
func readHistoryPage(ctx context.Context, read func() (any, error), wait func(time.Duration, string) error) ([]telegram.Message, error) {
	for attempt := 0; ; attempt++ {
		if err := transferGate(ctx); err != nil {
			return nil, err
		}
		result, err := read()
		reason := "network"
		if err == nil {
			page, e := accountHistoryMessages(result)
			if e == nil {
				return page, nil
			}
			err = e
			reason = fmt.Sprintf("response %T", result)
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		var rpc *gogram.ErrResponseCode
		switch {
		case strings.Contains(err.Error(), "could not save Telegram FloodWait"):
			return nil, errors.New("could not save Telegram wait")
		case errors.As(err, &rpc):
			reason = fmt.Sprintf("Telegram RPC %d", rpc.Code)
			if rpc.Code >= 400 && rpc.Code < 500 && rpc.Code != 420 && rpc.Code != 429 {
				return nil, errors.New(reason)
			}
		case errors.Is(err, context.DeadlineExceeded):
			reason = "timeout"
		}
		if attempt >= 8 {
			return nil, errors.New(reason + " after 8 retries")
		}
		delay := min(5*time.Second<<attempt, 2*time.Minute)
		if flood, ok := accountFloodDelay(err); ok {
			delay = max(delay, flood)
		}
		if e := wait(delay, reason); e != nil {
			return nil, e
		}
	}
}

func accountReadHistory(ctx context.Context, client *telegram.Client, req interface{ CRC() uint32 }, stage string) ([]telegram.Message, error) {
	return readHistoryPage(ctx, func() (any, error) { return accountRequest(ctx, client, req) }, func(d time.Duration, reason string) error {
		_app.Log.Warn(fmt.Sprintf("account transfer retry %s %s delay=%s", stage, reason, d))
		return waitForAccountForward(ctx, time.Now().Add(d), stage+" retry")
	})
}

func accountDestinationKeys(ctx context.Context, client *telegram.Client, destination, source *telegram.InputPeerChannel) (map[accountPostKey]struct{}, map[int32]struct{}, error) {
	keys := map[accountPostKey]struct{}{}
	forwarded := map[int32]struct{}{}
	var offset int32
	scanned := 0
	for {
		page, err := accountReadHistory(ctx, client, &telegram.MessagesGetHistoryParams{Peer: destination, OffsetID: offset, Limit: 100}, "destination")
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
		scanned += len(page)
		if scanned%5000 < len(page) {
			_app.Log.Info(fmt.Sprintf("account transfer destination checked=%d", scanned))
		}
		if next == 1 {
			return keys, forwarded, nil
		}
	}
}

func accountCopyHistory(ctx context.Context, client *telegram.Client, source, destination *telegram.InputPeerChannel, first, last int32, owner int64, delay time.Duration, reply func(string) error) error {
	key := fmt.Sprintf("%d/%d/%d/%d", owner, source.ChannelID, destination.ChannelID, first)
	dbCtx, cancel := context.WithTimeout(ctx, accountRequestTimeout)
	progress, err := _app.DB.AccountForwardCheckpoint(dbCtx, key)
	cancel()
	if err != nil {
		return reply("Could not load forwarding progress from MongoDB.")
	}
	if progress.Last >= int64(last) {
		return reply(fmt.Sprintf("This range is already complete. %d forwards confirmed.", progress.Copied))
	}
	forwardBatch.Lock()
	forwardBatch.copied = progress.Copied
	forwardBatch.stats.base = max(0, progress.Last-int64(first)+1)
	forwardBatch.stats.scanned = forwardBatch.stats.base
	forwardBatch.Unlock()
	save := func(lastID int64) error {
		progress.Last = lastID
		dbCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), accountRequestTimeout)
		defer cancel()
		return _app.DB.SaveAccountForwardCheckpoint(dbCtx, key, progress)
	}
	_app.Log.Info(fmt.Sprintf("account transfer checkpoint loaded: next=%d confirmed=%d", max(int64(first), progress.Last+1), progress.Copied))
	keys, forwarded, err := accountDestinationKeys(ctx, client, destination, source)
	if err != nil {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		_app.Log.Warn("account transfer destination stopped " + err.Error())
		return reply("Destination scan stopped (" + err.Error() + "). Progress is saved. No posts sent during this scan.")
	}
	firstConfirmation := true
	var skipped, unavailable int64
	for start := max(int64(first), progress.Last+1); start <= int64(last); start += 50 {
		end := min(start+49, int64(last))
		ids := make([]telegram.InputMessage, 0, end-start+1)
		for id := start; id <= end; id++ {
			ids = append(ids, &telegram.InputMessageID{ID: int32(id)})
		}
		page, err := accountReadHistory(ctx, client, &telegram.ChannelsGetMessagesParams{
			Channel: &telegram.InputChannelObj{ChannelID: source.ChannelID, AccessHash: source.AccessHash}, ID: ids,
		}, "source")
		if err != nil {
			return reply(fmt.Sprintf("Source read stopped at post %d (%s). Progress is saved.", start, err))
		}
		posts := make([]*telegram.MessageObj, 0, len(page))
		for _, item := range page {
			if post, ok := item.(*telegram.MessageObj); ok && int64(post.ID) >= start && int64(post.ID) <= end {
				posts = append(posts, post)
			}
		}
		slices.SortFunc(posts, func(a, b *telegram.MessageObj) int { return int(a.ID) - int(b.ID) })
		cursor := start
		for _, post := range posts {
			unavailable += int64(post.ID) - cursor
			cursor = int64(post.ID) + 1
			transferUpdate(int64(post.ID)-int64(first), skipped, unavailable)
			if transferGate(ctx) != nil {
				return reply("Stopped. Run the same command to resume.")
			}
			if post.Noforwards {
				unavailable++
				continue
			}
			if _, duplicate := forwarded[post.ID]; duplicate {
				skipped++
				continue
			}
			content, hasKey := accountContentKey(post)
			if _, duplicate := keys[content]; hasKey && duplicate {
				skipped++
				continue
			}
			if err := waitForAccountForward(ctx, progress.NextSend, "Forward delay"); err != nil {
				return reply(fmt.Sprintf("Stopped before source post %d. %d forwards confirmed. Run the same command to resume.", post.ID, progress.Copied))
			}
			// Save the next source ID before dispatch. Retries use the same Telegram random ID.
			if err := save(int64(post.ID) - 1); err != nil {
				return reply("Could not save the next forwarding checkpoint. No new post was sent.")
			}
			if err := accountSend(ctx, client, source, destination, owner, post.ID); err != nil {
				if ctx.Err() == nil {
					failedTransfer(1)
				}
				return reply(fmt.Sprintf("Stopped at source post %d after %d confirmed forwards. %s Run the same command to resume.", post.ID, progress.Copied, accountSendError(err)))
			}
			progress.Copied++
			progress.NextSend = time.Now().Add(delay)
			if err := save(int64(post.ID)); err != nil {
				return reply("Telegram confirmed a post, but MongoDB could not save the checkpoint. Rerun the same command to rescan the destination before resuming.")
			}
			if firstConfirmation {
				_app.Log.Info(fmt.Sprintf("first account forward confirmed post=%d total=%d", post.ID, progress.Copied))
				firstConfirmation = false
			}
			if hasKey {
				keys[content] = struct{}{}
			}
			forwardBatch.Lock()
			forwardBatch.copied = progress.Copied
			forwardBatch.Unlock()
		}
		unavailable += end - cursor + 1
		transferUpdate(end-int64(first)+1, skipped, unavailable)
		if err := save(end); err != nil {
			return reply("Could not save the forwarding checkpoint. Run the same command to resume.")
		}
	}
	return reply(fmt.Sprintf("Finished. %d forwards confirmed in total. This run skipped %d duplicates and %d unavailable or protected post IDs.", progress.Copied, skipped, unavailable))
}

func accountSend(ctx context.Context, client *telegram.Client, source, destination *telegram.InputPeerChannel, owner int64, id int32) error {
	fingerprint := sha256.Sum256([]byte(fmt.Sprintf("account-forward/%d/%d/%d/%d", owner, source.ChannelID, destination.ChannelID, id)))
	randomID := int64(binary.LittleEndian.Uint64(fingerprint[:8]))
	response, err := accountRequest(ctx, client, &telegram.MessagesForwardMessagesParams{
		FromPeer: source, ToPeer: destination, ID: []int32{id}, RandomID: []int64{randomID}, Silent: true, DropAuthor: true,
	})
	if err != nil {
		return err
	}
	var updates []telegram.Update
	switch result := response.(type) {
	case *telegram.UpdatesObj:
		updates = result.Updates
	case *telegram.UpdatesCombined:
		updates = result.Updates
	}
	for _, update := range updates {
		if confirmed, ok := update.(*telegram.UpdateMessageID); ok && confirmed.RandomID == randomID {
			return nil
		}
	}
	return fmt.Errorf("Telegram returned no matching forward confirmation")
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
