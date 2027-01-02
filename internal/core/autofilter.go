package core

import (
	"context"
	"fmt"
	"strconv"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/format"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/pkg/callbackdata"
	"github.com/Jisin0/autofilterbot/pkg/conversation"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

// PrivateAutofilter provides the same search experience in direct messages as in groups.
// Replies to active admin setup conversations must not be treated as filenames.
func PrivateAutofilter(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.Message == nil || ctx.Message.From == nil || conversation.ActiveListeners.HasMatch(ctx.Message) {
		return nil
	}
	if handled, err := aliasEditReply(bot, ctx.Message); handled {
		return err
	}
	if ctx.Data == nil {
		ctx.Data = make(map[string]any)
	}
	ctx.Data["directImportSearch"] = true
	return Autofilter(bot, ctx)
}

func Autofilter(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg, err := _autofilter(bot, ctx)
	if err != nil {
		_app.Log.Warn("autofilter error", zap.Error(err))
	}

	if msg != nil && _app.Config.GetAutodeleteTime() != 0 {
		err := _app.AutoDelete.SaveMessage(msg, time.Minute*time.Duration(_app.Config.AutodeleteTime))
		if err != nil {
			_app.Log.Warn("autofilter: save autodelete failed", zap.Error(err))
		}
	}

	return nil
}

// autofilter runs the autofilter task and returns the sent message.
func _autofilter(bot *gotgbot.Bot, ctx *ext.Context) (*gotgbot.Message, error) {
	started := time.Now()
	var (
		query        string
		inputMessage gotgbot.MaybeInaccessibleMessage
		fromUser     *gotgbot.User
	)

	switch {
	case ctx.CallbackQuery != nil:
		c := ctx.CallbackQuery

		// callback data structure: af:<query>_<user_id>
		callbackData := callbackdata.FromString(c.Data)
		if len(callbackData.Path) > 0 && callbackData.Path[0] == "sug" {
			// Suggestions always re-run the existing search path so movie cards,
			// season sorting, and file delivery behave unchanged.
			suggested, ok := suggestionFromCallback(c.Data, c.From.Id, c.Message.GetChat().Id)
			if !ok {
				_, _ = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Suggestion expired or unavailable. Search again.", ShowAlert: true})
				return nil, nil
			}
			blocked, e := _app.DB.IsUserBlocked(c.From.Id)
			if e != nil || blocked || !SearchAllowed(c.From.Id) {
				_, _ = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Search temporarily unavailable.", ShowAlert: true})
				return nil, nil
			}
			_, _ = c.Answer(bot, nil)
			query = suggested
			inputMessage = c.Message
			fromUser = &c.From
			defer _app.DB.LogSearch(query)
			break
		}
		if len(callbackData.Args) < 2 {
			_, err := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{
				Text:      "Malformed Query: Not Enough Arguments",
				ShowAlert: true,
			})

			_app.Log.Warn("autofilter: bad callback data", zap.Strings("args", callbackData.Args))

			return nil, err
		}

		userId, err := strconv.ParseInt(callbackData.Args[1], 10, 64)
		if err != nil {
			_, err := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{
				Text:      "Sorry An Error occurred :{",
				ShowAlert: true,
			})
			_app.Log.Warn("autofilter: parse user id failed", zap.Error(err))

			return nil, err
		}

		if c.From.Id != userId {
			_, err := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{
				Text:      "You Can't Use This Button!", //TODO: customize
				ShowAlert: true,
			})

			return nil, err
		}

		inputMessage = c.Message
		if m, ok := c.Message.(*gotgbot.Message); ok {
			inputMessage = m.ReplyToMessage
		}

		query = callbackData.Args[0]
		fromUser = &c.From
	case ctx.Message != nil:
		m := ctx.Message

		text := m.Text
		if text == "" {
			return nil, nil
		}

		if autofilter.IsBadQuery(text, m.Entities) {
			_app.Log.Debug("autofilter: bad query", zap.String("text", text), zap.Any("entities", m.Entities))
			return nil, nil
		}

		text = autofilter.Sanitize(text)

		inputMessage = m
		query = text
		fromUser = m.From
	default:
		_app.Log.Warn("autofilter: unsupported update type", zap.Int64("update_id", ctx.UpdateId))
		return nil, nil
	}

	if ctx.Message != nil {
		if !CheckSearchAccess(bot, ctx) {
			return nil, nil
		}
		handled, filterErr := handleKeywordReply(bot, ctx)
		if filterErr != nil {
			_app.Log.Warn("keyword reply lookup failed", zap.Error(filterErr))
		}
		if handled {
			return nil, nil
		}
		defer _app.DB.LogSearch(query)
	}
	search := parseMovieSearch(query)
	if ctx.Message != nil {
		recordActivity(fromUser.Id, "search", query, search.audio)
	}
	searchContext, cancel := context.WithTimeout(_app.Ctx, 15*time.Second)
	defer cancel()
	options := fullSeriesSearchOptions{perPage: _app.Config.GetMaxPerPage()}
	key := catalogKey{search, options.GetMaxPerPage(), _app.DB.CatalogRevision()}
	lookupStart := time.Now()
	var regularTime, premiumTime, sendTime time.Duration
	pages, hit, err := searchCatalogCache.fetch(searchContext, key, func() (titlePages, error) {
		return searchMovieTitles(search.title, lookupTitleAlias(searchContext).forYear(search.year), func(title string) ([]autofilter.Files, error) {
			begin := time.Now()
			defer func() { regularTime += time.Since(begin) }()
			cursor, err := _app.DB.SearchMovieCandidates(searchContext, title, search.year, search.audio != "")
			if err != nil {
				return nil, err
			}
			defer cursor.Close(context.Background())
			return audioSearchFiles(searchContext, cursor, options, search.audio, _app.DB.FindTamilDubCaptionTags)
		}, func(title string) ([]autofilter.Files, error) {
			begin := time.Now()
			defer func() { premiumTime += time.Since(begin) }()
			candidate := search
			candidate.title = title
			return premiumSearchPages(searchContext, candidate, options.GetMaxPerPage())
		})
	})
	lookupTime := time.Since(lookupStart)
	defer func() {
		_app.Log.Info("search timing", zap.Bool("cache_hit", hit),
			zap.Int64("access_ms", lookupStart.Sub(started).Milliseconds()),
			zap.Int64("lookup_ms", lookupTime.Milliseconds()), zap.Int64("regular_ms", regularTime.Milliseconds()),
			zap.Int64("premium_ms", premiumTime.Milliseconds()), zap.Int64("result_send_ms", sendTime.Milliseconds()),
			zap.Int64("total_ms", time.Since(started).Milliseconds()))
	}()
	if err != nil {
		_app.Log.Warn("autofilter: search files failed", zap.Error(err))
		return bot.SendMessage(inputMessage.GetChat().Id, "<i>I'm Having Some Database Issues Right Now 😓\nPlease Try Again Later!</i>", &gotgbot.SendMessageOpts{
			ReplyParameters: &gotgbot.ReplyParameters{
				MessageId: inputMessage.GetMessageId(),
			},
			ParseMode: gotgbot.ParseModeHTML,
		})
	}

	resultQuery := query
	if pages.title != search.title {
		resultQuery = query + " → " + pages.title
	}
	search.title = pages.title
	files, premiumPages, premiumErr := pages.regular, pages.premium, pages.premiumErr
	if premiumErr != nil {
		_app.Log.Warn("premium search unavailable", zap.Error(premiumErr))
	}
	var adminRow []gotgbot.InlineKeyboardButton
	var notice string
	if premiumErr == nil && searchContext.Err() == nil {
		if discussionSources.accepts(ctx.Message, time.Now()) {
			queueDiscussion(ctx.Message, search)
		} else if ctx.Data["directImportSearch"] == true {
			if q, ok := privateTitle(ctx.Message, search); ok {
				if len(files) > 0 || len(premiumPages) > 0 {
					if importReady.Load() {
						queueDiscussion(ctx.Message, search)
					}
				} else if !conversationText.MatchString(q.Title) || q.Year != "" || newImportPlan(q.Title, q.Year, q.Audio).series {
					notice = queuePrivateMiss(searchContext, ctx.Message, q) + "\n\n"
					adminRow = adminRequestButton(ctx.Message.From.Id, q)
				}
			}
		}
	}
	if len(files) == 0 && len(premiumPages) == 0 {
		if premiumErr == nil && searchContext.Err() == nil && ctx.Message != nil {
			if q, ok := trackMissingRequest(ctx.Message, search); ok && ctx.Message.Chat.Id < 0 && (ctx.Message.Chat.Type == "supergroup" || ctx.Message.Chat.Type == "group") {
				adminRow = reviewButton(requestOwner(ctx.Message), ctx.Message.Chat.Id, q)
			}
		}
		if search.audio == "" && search.year == "" {
			suggestions, suggestErr := SuggestTitles(search.title)
			if suggestErr == nil && len(suggestions) > 0 {
				token := saveSuggestionSession(fromUser.Id, inputMessage.GetChat().Id, suggestions)
				text := notice + "🔎 No exact match for “" + query + "”.\nDid you mean one of these? Tap to search:"
				return bot.SendMessage(inputMessage.GetChat().Id, text, &gotgbot.SendMessageOpts{
					ReplyParameters: &gotgbot.ReplyParameters{MessageId: inputMessage.GetMessageId()},
					ReplyMarkup:     gotgbot.InlineKeyboardMarkup{InlineKeyboard: addImportPrompt(suggestionButtons(token, suggestions), adminRow)},
				})
			}
		}
		rows := [][]gotgbot.InlineKeyboardButton{
			{{Text: "Sᴇᴀʀᴄʜ Oɴ Gᴏᴏɢʟᴇ 🔎", Url: fmt.Sprintf("https://google.com/?q=%s", query)}},
			{{Text: "Cᴏᴘʏ", CopyText: &gotgbot.CopyTextButton{Text: query}}, button.Close(fromUser.Id)},
		}
		if inputMessage.GetChat().Type == "private" && len("notify|"+query) <= 64 {
			rows = append([][]gotgbot.InlineKeyboardButton{{{Text: "Notify me when available", CallbackData: "notify|" + query}}}, rows...)
		}
		rows = addImportPrompt(rows, adminRow)
		vals := _app.BasicMessageValues(ctx, map[string]any{"query": query})
		return bot.SendMessage(inputMessage.GetChat().Id, notice+format.KeyValueFormat(_app.Config.GetNoResultText(), vals), &gotgbot.SendMessageOpts{
			ReplyParameters: &gotgbot.ReplyParameters{
				MessageId: inputMessage.GetMessageId(),
			},
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows},
			ParseMode:   gotgbot.ParseModeHTML,
		})
	}

	// Present recognized series episodes in season/episode order across pages.
	files = distinctRegularPages(files, options.GetMaxPerPage())
	autofilter.SortSearchResults(files, search.title)
	originalLanguage := originalLanguageForSearch(_app.Ctx, search, files)
	var warn string
	if _app.Config.GetAutodeleteTime() != 0 {
		warn = fmt.Sprintf("<blockquote><b>⚠️ 𝖳𝗁𝗂𝗌 𝖬𝖾𝗌𝗌𝖺𝗀𝖾 𝖶𝗂𝗅𝗅 𝖡𝖾 𝖠𝗎𝗍𝗈𝗆𝖺𝗍𝗂𝖼𝖺𝗅𝗅𝗒 𝖣𝖾𝗅𝖾𝗍𝖾𝖽 𝖨𝗇 %d 𝖬𝗂𝗇𝗎𝗍𝖾𝗌</b></blockquote>", _app.Config.AutodeleteTime)
	}

	var (
		buttons  = make([][]gotgbot.InlineKeyboardButton, 0, options.GetMaxPerPage()+2)
		uniqueId = functions.RandString(15)
	)

	var audioSections []string
	var alternates map[string]autofilter.Files
	if useMovieAudioPages(search.title, files) {
		files, alternates = groupMovieButtons(files)
		files, audioSections = audioPages(files, originalLanguage, search.audio, options.GetMaxPerPage())
	} else if len(premiumPages) == 0 && (!hasEpisodes(files) || hasMixedMovieFranchise(search.title, files)) {
		groups, groupErr := directMovieGroupsFromDB(files)
		if groupErr != nil {
			_app.Log.Warn("autofilter: movie language tags unavailable", zap.Error(groupErr))
			buttons = append(buttons, []gotgbot.InlineKeyboardButton{{Text: "⚠️ Language tags unavailable — original files below", CallbackData: "ignore"}})
			buttons = append(buttons, headerRow(uniqueId, 0))
			buttons = append(buttons, downloadHelpButton())
			buttons = append(buttons, filterButtons(uniqueId)...)
			buttons = append(buttons, searchFileRows(uniqueId, originalLanguage, files[0], len(files) == 1, inputMessage.GetChat().Id, bot.Username, _app.Config)...)
			buttons = append(buttons, footerRow(uniqueId, 0, len(files)))
		} else {
			kind := groups.firstKind()
			if search.audio == "tam" && len(groups.TamilVideos) > 0 {
				kind = "ta"
			}
			buttons = directFileKeyboard(uniqueId, groups, kind, 0, inputMessage.GetChat().Id, bot.Username, _app.Config, originalLanguage, search.title)
		}
	} else if len(premiumPages) == 0 {
		buttons = append(buttons, headerRow(uniqueId, 0))
		buttons = append(buttons, downloadHelpButton())
		buttons = append(buttons, filterButtons(uniqueId)...)
		buttons = append(buttons, searchFileRows(uniqueId, originalLanguage, files[0], len(files) == 1, inputMessage.GetChat().Id, bot.Username, _app.Config)...)
		buttons = append(buttons, footerRow(uniqueId, 0, len(files)))
	}

	result := &autofilter.SearchResult{
		UniqueId: uniqueId, Query: query, FromUser: fromUser.Id,
		ChatID: inputMessage.GetChat().Id, OriginalLanguage: originalLanguage, FranchiseTitle: search.title,
		Files: files, PremiumFiles: premiumPages, AudioSections: audioSections, Alternates: alternates,
	}
	if len(premiumPages) > 0 {
		unlocked := false
		if inputMessage.GetChat().Type == "private" {
			expiry, err := _app.DB.PremiumExpiry(searchContext, fromUser.Id)
			unlocked = err == nil && expiry.After(time.Now())
		}
		buttons = premiumSearchKeyboard(result, 0, bot.Username, _app.Config, unlocked)
	} else if len(audioSections) > 0 {
		buttons = movieAudioKeyboard(result, 0, bot.Username, _app.Config)
	} else if groups, movies := splitSeriesResults(files); len(groups) > 0 {
		if (len(groups) > 1 && groups[0].title == groups[len(groups)-1].title) || (len(movies) > 0 && !hasMixedMovieFranchise(search.title, files)) {
			buttons = seriesKeyboard(result, -1, 0, bot.Username, _app.Config)
		} else if len(groups) > 1 {
			buttons = append([][]gotgbot.InlineKeyboardButton{seasonsRow(uniqueId)}, buttons...)
		} else if result.ChatID == result.FromUser {
			buttons = append(buttons, followSeriesRow(uniqueId, 0))
		}
	}

	text := format.KeyValueFormat(_app.Config.GetResultTemplate(), _app.BasicMessageValues(ctx, map[string]any{"query": resultQuery, "warn": warn}))

	sendStart := time.Now()
	msg, err := bot.SendMessage(inputMessage.GetChat().Id, text, &gotgbot.SendMessageOpts{
		ReplyParameters: &gotgbot.ReplyParameters{
			MessageId: inputMessage.GetMessageId(),
		},
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: buttons},
		ParseMode:   gotgbot.ParseModeHTML,
	})
	sendTime = time.Since(sendStart)
	if err != nil {
		_app.Log.Warn("autofilter: send result failed", zap.Error(err))
	}

	if err == nil && msg != nil && ctx.Message != nil && ctx.Message.Chat.Type == "private" {
		maybeSendAdsGram(bot, ctx, fromUser.Id)
	}

	err = _app.Cache.Autofilter.Save(result)
	if err != nil {
		_app.Log.Warn("autfilter: save cache failed", zap.Error(err), zap.String("query", query))
	}

	return msg, nil
}

// The DB fetches up to 500 matches so earlier seasons aren't lost to newest-first
// limits. Sorting happens before pagination; this is a bounded result window.
type fullSeriesSearchOptions struct{ perPage int }

func (o fullSeriesSearchOptions) GetMaxResults() int { return 500 }
func (o fullSeriesSearchOptions) GetMaxPerPage() int {
	if o.perPage <= 0 || o.perPage > 20 {
		return 10
	}
	return o.perPage
}
func (o fullSeriesSearchOptions) GetMaxPages() int { return 500 / o.GetMaxPerPage() }

func headerRow(uniqueId string, pageIndex int) []gotgbot.InlineKeyboardButton {
	return []gotgbot.InlineKeyboardButton{allButton(uniqueId, pageIndex), selectButton(uniqueId, pageIndex)}
}

func allButton(uniqueId string, pageIndex int) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "ᴀʟʟ", CallbackData: fmt.Sprintf("all|%s_%d", uniqueId, pageIndex)}
}

func selectButton(uniqueId string, pageIndex int) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "sᴇʟᴇᴄᴛ", CallbackData: fmt.Sprintf("sel|%s_%d", uniqueId, pageIndex)}
}

func footerRow(uniqueId string, pageIndex, totalPages int) []gotgbot.InlineKeyboardButton {
	btns := make([]gotgbot.InlineKeyboardButton, 0, 3)
	if pageIndex != 0 {
		btns = append(btns, backButton(uniqueId, pageIndex-1))
	}

	btns = append(btns, gotgbot.InlineKeyboardButton{Text: fmt.Sprintf("📑 𝗣𝗔𝗚𝗘 %d/%d", pageIndex+1, totalPages), CallbackData: "ignore"})

	if pageIndex+1 != totalPages {
		btns = append(btns, nextButton(uniqueId, pageIndex+1))
	}

	return btns
}

func backButton(uniqueId string, pageIndex int) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "« ʙᴀᴄᴋ", CallbackData: fmt.Sprintf("navg|%s_%d", uniqueId, pageIndex)}
}

func nextButton(uniqueId string, pageIndex int) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "ɴᴇxᴛ »", CallbackData: fmt.Sprintf("navg|%s_%d", uniqueId, pageIndex)}
}
