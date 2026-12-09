package core

import (
	"context"
	"errors"
	"fmt"
	"html"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf16"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/index"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/amarnathcjd/gogram/telegram"
	"golang.org/x/text/unicode/norm"
)

var recommendationCaptionsRunning atomic.Bool

var legacyRecommendationBot = regexp.MustCompile(`(?i)@(?:cbmoviesbot|cine_buddybot|cinebuddy1bot)\b`)

const recommendationInstructions = `🎬 How to Get Movies ?

Follow these steps 👇
1. Open @AutofilterMGbot
2. Tap START
3. Send the Movie Name
4. You will get movie files

<b>OR</b>

Just comment the movie name below this post.You will get movie files

<b>© TEAM CINE BUDDY</b>
അഭിപ്രായം പങ്കുവെക്കു 👇`

func recommendationCaption(original string) (string, bool) {
	if !legacyRecommendationBot.MatchString(original) {
		return "", false
	}
	fields := make(map[string]string)
	for _, line := range strings.Split(original, "\n") {
		label, value, ok := strings.Cut(line, ":")
		if ok {
			key := strings.ToLower(strings.TrimSpace(norm.NFKC.String(label)))
			fields[key] = strings.TrimSpace(value)
		}
	}
	title := fields["movies name"]
	if title == "" {
		title = fields["movie name"]
	}
	language, genre, malayalam := fields["language"], fields["genre"], fields["malayalam sub"]
	if title == "" {
		return "", false
	}
	tamil := fields["tamil dubb"]
	if tamil == "" {
		tamil = fields["tamil dubbed"]
	}
	tamilLine := ""
	switch strings.ToLower(strings.TrimSpace(strings.TrimSuffix(tamil, "✅"))) {
	case "", "available", "yes":
		if tamil != "" {
			tamilLine = "\n<b>Tamil Dubb:</b> ✅"
		}
	}
	var caption strings.Builder
	caption.WriteString("<b>Movies Name :</b> " + html.EscapeString(title) + "\n\n")
	for _, field := range []struct{ label, value string }{
		{"Language :", language}, {"Genre :", genre}, {"Malayalam Sub:", malayalam},
	} {
		if field.value != "" {
			fmt.Fprintf(&caption, "<b>%s</b> %s\n", field.label, html.EscapeString(field.value))
		}
	}
	rendered := strings.TrimRight(caption.String(), "\n") + tamilLine + "\n\n" + recommendationInstructions
	plain := html.UnescapeString(strings.NewReplacer("<b>", "", "</b>", "").Replace(rendered))
	return rendered, len(utf16.Encode([]rune(plain))) <= 1024
}

// RewriteRecommendationCaptions updates in place, stopping at the first failed edit.
func RewriteRecommendationCaptions(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	args := ctx.Args()
	first := int64(1)
	var last int64
	var parseErr error
	if len(args) == 2 || len(args) == 3 {
		last, parseErr = strconv.ParseInt(args[1], 10, 32)
		if len(args) == 3 && parseErr == nil {
			first, parseErr = strconv.ParseInt(args[2], 10, 32)
		}
	}
	if parseErr != nil || first < 1 || last < first {
		_, err := ctx.Message.Reply(bot, "Usage: /updatecaptions <last post ID> [resume from post ID]", nil)
		return err
	}
	if !recommendationCaptionsRunning.CompareAndSwap(false, true) {
		_, err := ctx.Message.Reply(bot, "A caption update is already running.", nil)
		return err
	}
	defer recommendationCaptionsRunning.Store(false)
	work, cancel := context.WithTimeout(_app.Ctx, 20*time.Minute)
	defer cancel()
	chat, err := functions.GetChatFromUsername(bot, "Cine_budd_y")
	if err != nil {
		_, err = ctx.Message.Reply(bot, "Could not resolve Movies Recommendations.", nil)
		return err
	}
	member, err := bot.GetChatMemberWithContext(work, chat.Id, bot.Id, nil)
	admin, ok := member.(gotgbot.ChatMemberAdministrator)
	if err != nil || !ok || !admin.CanEditMessages {
		_, err = ctx.Message.Reply(bot, "Give the bot Edit Messages permission in Movies Recommendations, then retry.", nil)
		return err
	}
	total := last - first + 1
	var checked int64
	var updated, review int
	var firstUpdated, lastUpdated int32
	progressText := func(label string) string {
		return fmt.Sprintf("%s Movies Recommendations captions (#%d–#%d)\n\n%s\n%d captions updated · %d need review",
			label, first, last, recommendationProgressBar(checked, total), updated, review)
	}
	progress, err := ctx.Message.Reply(bot, progressText("Updating"), nil)
	if err != nil {
		return err
	}
	editOpts := &gotgbot.EditMessageTextOpts{RequestOpts: &gotgbot.RequestOpts{Timeout: 3 * time.Second}}
	lastUpdate := time.Now()
	err = index.VisitChannelPosts(work, bot.Token, chat.Id, int32(first), int32(last), func(id int32, post *telegram.MessageObj) (visitErr error) {
		defer func() {
			if visitErr != nil {
				return
			}
			checked = int64(id) - first + 1
			if checked < total && time.Since(lastUpdate) >= 5*time.Second {
				lastUpdate = time.Now()
				_, _, _ = progress.EditText(bot, progressText("Updating"), editOpts)
			}
		}()
		if post == nil || !legacyRecommendationBot.MatchString(post.Message) {
			return nil
		}
		switch post.Media.(type) {
		case *telegram.MessageMediaDocument, *telegram.MessageMediaPhoto:
		default:
			review++
			return nil
		}
		caption, ok := recommendationCaption(post.Message)
		if !ok {
			review++
			return nil
		}
		if err := editRecommendationCaption(work, bot, chat.Id, int64(post.ID), caption); err != nil {
			return err
		}
		updated++
		if firstUpdated == 0 {
			firstUpdated = id
		}
		lastUpdated = id
		return nil
	})
	status := progressText("Finished updating")
	if err != nil {
		status = progressText("Stopped updating") + "\n" + err.Error()
	}
	if updated > 0 {
		status += fmt.Sprintf("\n\nFirst updated: https://t.me/Cine_budd_y/%d\nLast updated: https://t.me/Cine_budd_y/%d", firstUpdated, lastUpdated)
	}
	editOpts.LinkPreviewOptions = &gotgbot.LinkPreviewOptions{IsDisabled: true}
	if _, _, err := progress.EditText(bot, status, editOpts); err == nil {
		return nil
	}
	_, replyErr := ctx.Message.Reply(bot, status, nil)
	return replyErr
}

func recommendationProgressBar(checked, total int64) string {
	const width = 10
	filled := checked * width / total
	return fmt.Sprintf("%s%s %d%% (%d/%d post IDs checked)",
		strings.Repeat("█", int(filled)), strings.Repeat("░", int(width-filled)), checked*100/total, checked, total)
}

func editRecommendationCaption(ctx context.Context, bot *gotgbot.Bot, channelID, postID int64, caption string) error {
	opts := &gotgbot.EditMessageCaptionOpts{
		ChatId: channelID, MessageId: postID, Caption: caption, ParseMode: "HTML",
		RequestOpts: &gotgbot.RequestOpts{Timeout: 25 * time.Second},
	}
	const maxTransientFailures = 4
	for transientFailures := 0; ; {
		_, _, err := bot.EditMessageCaptionWithContext(ctx, opts)
		if err == nil {
			return nil
		}
		var apiErr *gotgbot.TelegramError
		delay := time.Second
		if errors.As(err, &apiErr) {
			if strings.Contains(strings.ToLower(apiErr.Description), "message is not modified") {
				// Telegram may have applied a previous request whose response was lost.
				return nil
			}
			if apiErr.Code == 429 && apiErr.ResponseParams != nil && apiErr.ResponseParams.RetryAfter > 0 {
				delay = time.Duration(apiErr.ResponseParams.RetryAfter) * time.Second
			} else if apiErr.Code < 500 && apiErr.Code != 429 {
				return fmt.Errorf("post %d: Telegram rejected the edit (HTTP %d)", postID, apiErr.Code)
			} else {
				transientFailures++
			}
		} else {
			transientFailures++
		}
		if transientFailures >= maxTransientFailures {
			return fmt.Errorf("post %d: Telegram did not confirm the edit after %d attempts", postID, maxTransientFailures)
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("post %d: caption update paused before Telegram confirmed the edit", postID)
		case <-time.After(delay):
		}
	}
}
