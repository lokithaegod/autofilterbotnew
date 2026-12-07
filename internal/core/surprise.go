package core

import (
	"context"
	"crypto/sha256"
	"fmt"
	"math/rand/v2"
	"regexp"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/model/message"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

func addSurpriseButton(welcome *message.Message, chatType string) {
	if chatType != "private" {
		return
	}
	// Copy the outer slice so configured welcome buttons can be shared safely.
	rows := append([][]button.InlineKeyboardButton(nil), welcome.Keyboard...)
	welcome.Keyboard = append(rows, []button.InlineKeyboardButton{{
		Text: "🎲 Surprise Me", CallbackData: "surprise|all",
	}})
}

type surpriseMovie struct {
	fileID string
	title suggestedTitle
	key   string
	video bool
	subs  bool
}

var surpriseSeasonMarker = regexp.MustCompile(`(?i)(?:^|[ ._\-])(?:s[0-9]{1,2}|season[ ._\-]+[0-9]{1,2})(?:[^a-z0-9]|$)`)

func surpriseMovies(files autofilter.Files, tags map[string]bool, malayalamOnly bool, exclude string) []surpriseMovie {
	positions := make(map[string]int)
	var movies []surpriseMovie
	for _, file := range files {
		name := sourceFileName(file.File)
		title, year, key, ok := titleFromFilename(name)
		if !ok || file.Hidden || title == "" || surpriseSeasonMarker.MatchString(name) {
			continue
		}
		isVideo := captiontags.IsVideoUpload(name, file.FileType == "video")
		priority := malayalamSubtitlePriority(file, tags[file.UniqueId])
		isSubbed := priority == malayalamSubbedVideo || priority == malayalamSubtitleFile
		if !isVideo && !isSubbed {
			continue
		}
		i, found := positions[key]
		if !found {
			i = len(movies)
			positions[key] = i
			hash := sha256.Sum256([]byte(key))
			movies = append(movies, surpriseMovie{
				key:   fmt.Sprintf("%x", hash[:6]),
				title: suggestedTitle{Label: title + " (" + year + ")", Query: title + " " + year},
			})
		}
		if isVideo && !movies[i].video {
			movies[i].fileID = file.UniqueId
		}
		movies[i].video = movies[i].video || isVideo
		movies[i].subs = movies[i].subs || isSubbed
	}
	var eligible []surpriseMovie
	for _, movie := range movies {
		if movie.video && (!malayalamOnly || movie.subs) && movie.key != exclude {
			eligible = append(eligible, movie)
		}
	}
	return eligible
}

func surpriseCandidates(ctx context.Context, filter mongo.CatalogFilter, limit int64, malayalamOnly bool, exclude string) ([]surpriseMovie, error) {
	cursor, err := _app.DB.CatalogCursor(ctx, filter, limit)
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	var files autofilter.Files
	var ids []string
	for int64(len(files)) < limit && cursor.Next(ctx) {
		var f autofilter.File
		if err := cursor.Decode(&f.File); err != nil {
			return nil, err
		}
		files = append(files, f)
		if malayalamOnly {
			ids = append(ids, f.UniqueId)
		}
	}
	if err := cursor.Err(); err != nil {
		return nil, err
	}
	var tags map[string]bool
	if malayalamOnly {
		tags, err = _app.DB.FindMalayalamCaptionTagsContext(ctx, ids)
		if err != nil {
			return nil, err
		}
	}
	return surpriseMovies(files, tags, malayalamOnly, exclude), nil
}

func chooseSurpriseMovie(ctx context.Context, malayalamOnly bool, exclude string) (surpriseMovie, bool, error) {
	top, err := _app.DB.TopSearchesContext(ctx, 16)
	if err != nil {
		return surpriseMovie{}, false, err
	}
	// Rerolls draw from popular search terms without repeatedly picking #1.
	rand.Shuffle(len(top), func(i, j int) { top[i], top[j] = top[j], top[i] })
	for _, item := range top[:min(6, len(top))] {
		query := parseMovieSearch(item.Query)
		if query.title == "" {
			continue
		}
		movies, err := surpriseCandidates(ctx, mongo.CatalogFilter{Query: query.title, Year: query.year}, 35, malayalamOnly, exclude)
		if err != nil {
			return surpriseMovie{}, false, err
		}
		if len(movies) > 0 {
			return movies[rand.IntN(len(movies))], true, nil
		}
	}
	// New or lightly used libraries may have no eligible popular searches.
	movies, err := surpriseCandidates(ctx, mongo.CatalogFilter{Category: "movies"}, 200, malayalamOnly, exclude)
	if err != nil || len(movies) == 0 {
		return surpriseMovie{}, false, err
	}
	return movies[rand.IntN(len(movies))], true, nil
}

func SurpriseMovieCallback(bot *gotgbot.Bot, ctx *ext.Context) error {
	c := ctx.CallbackQuery
	if c == nil || c.Message == nil || c.Message.GetChat().Type != "private" {
		return nil
	}
	parts := strings.Split(c.Data, "|")
	if len(parts) < 2 || len(parts) > 3 || (parts[1] != "all" && parts[1] != "ml") {
		return nil
	}
	blocked, err := _app.DB.IsUserBlocked(c.From.Id)
	if err != nil || blocked || !SearchAllowed(c.From.Id) {
		_, err = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Discovery is unavailable right now.", ShowAlert: true})
		return err
	}
	_, _ = c.Answer(bot, nil)
	mode, exclude := parts[1], ""
	if len(parts) == 3 {
		exclude = parts[2]
	}
	malayalamOnly := mode == "ml"
	work, cancel := context.WithTimeout(_app.Ctx, 10*time.Second)
	defer cancel()
	pick, ok, err := chooseSurpriseMovie(work, malayalamOnly, exclude)
	if err != nil {
		_app.Log.Warn("surprise movie lookup failed", zap.Error(err))
		_, err = bot.SendMessage(c.From.Id, "Could not pick a movie right now. Try again shortly.", nil)
		return err
	}

	toggle := gotgbot.InlineKeyboardButton{Text: "📜 Malayalam Sub Only", CallbackData: "surprise|ml|"}
	if malayalamOnly {
		toggle = gotgbot.InlineKeyboardButton{Text: "🎬 All movies", CallbackData: "surprise|all|"}
	}
	text := "No eligible movie found. Try again or switch modes."
	if exclude != "" {
		text = "No other eligible movie found. Try again or switch modes."
	}
	rows := [][]gotgbot.InlineKeyboardButton{{
		{Text: "🎲 Reroll", CallbackData: "surprise|" + mode + "|" + exclude}, toggle,
	}}
	if ok {
		token := saveSuggestionSession(c.From.Id, c.Message.GetChat().Id, []suggestedTitle{pick.title})
		text = "🎲 Surprise Me\n\n🎬 " + pick.title.Label
		if malayalamOnly {
			text += "\n📜 Malayalam subtitles available"
		}
		rows[0][0].CallbackData = "surprise|" + mode + "|" + pick.key
		rows = append([][]gotgbot.InlineKeyboardButton{{{Text: "📁 Get files", CallbackData: "sug|" + token + "_0"}}}, rows...)
	}
	keyboard := gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
	if len(parts) == 2 {
		_, err = bot.SendMessage(c.From.Id, text, &gotgbot.SendMessageOpts{ReplyMarkup: keyboard})
	} else {
		_, _, err = c.Message.EditText(bot, text, &gotgbot.EditMessageTextOpts{ReplyMarkup: keyboard})
	}
	return err
}
