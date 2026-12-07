package core

import (
	"context"
	"fmt"
	"net/url"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

const weeklyTitlePrefix = "week_"
const weeklyHeading = "🍿 This Week in Cine Buddy"

func ThisWeek(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !CheckSearchAccess(bot, ctx) {
		return nil
	}

	queryCtx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	cutoff := time.Now().Add(-7 * 24 * time.Hour).Unix()
	movies, err := surpriseCandidates(queryCtx, mongo.CatalogFilter{Category: "movies", Since: cutoff}, 500, true, "")
	if err != nil {
		_app.Log.Warn("weekly collection lookup failed", zap.Error(err))
		_, sendErr := ctx.Message.Reply(bot, "Couldn't load this week's collection. Try again shortly.", nil)
		return sendErr
	}

	botURL := "https://t.me/" + bot.Username
	rows := make([][]gotgbot.InlineKeyboardButton, 0, 11)
	for _, movie := range movies {
		if movie.fileID == "" || len(weeklyTitlePrefix)+len(movie.fileID) > 64 {
			continue
		}
		rows = append(rows, []gotgbot.InlineKeyboardButton{{
			Text: movie.title.Label, Url: botURL + "?start=" + weeklyTitlePrefix + url.QueryEscape(movie.fileID),
		}})
		if len(rows) == 10 {
			break
		}
	}

	if len(rows) == 0 {
		_, err := ctx.Message.Reply(bot, weeklyHeading+"\n\nNo movies with Malayalam subtitles found in the last 7 days.", nil)
		return err
	}
	share := url.Values{"url": {botURL + "?start=thisweek"}, "text": {weeklyHeading}}
	rows = append(rows, []gotgbot.InlineKeyboardButton{{
		Text: "Share This Week", Url: "https://t.me/share/url?" + share.Encode(),
	}})
	_, err = ctx.Message.Reply(bot, weeklyHeading+"\n\nMovies with Malayalam subtitles from the last 7 days.", &gotgbot.SendMessageOpts{
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows},
	})
	return err
}

func openWeeklyTitle(bot *gotgbot.Bot, ctx *ext.Context, fileID string) error {
	file, err := _app.DB.GetFile(fileID)
	if err == nil && file != nil && !file.Hidden {
		title, year, _, ok := titleFromFilename(sourceFileName(*file))
		if ok {
			search := *ctx
			message := *ctx.Message
			message.Text = fmt.Sprintf("%s %s", title, year)
			message.Entities = nil
			search.Message = &message
			return Autofilter(bot, &search)
		}
	}
	_, err = ctx.Message.Reply(bot, "This title is no longer available from this collection. Open /thisweek for the latest list.", nil)
	return err
}
