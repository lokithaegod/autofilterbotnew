package core

import (
	"context"
	"fmt"
	"sort"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func premiumSearchPages(ctx context.Context, search movieSearch, perPage int) ([]autofilter.Files, error) {
	const maxResults = 500
	cursor, err := _app.DB.SearchPremiumFiles(ctx, search.title, search.year, maxResults)
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	pages, err := collectSearchFiles(ctx, cursor, maxResults, perPage, search.audio, _app.DB.FindTamilDubCaptionTags, false)
	if err != nil {
		return nil, err
	}
	pages = distinctPremiumPages(pages, perPage)
	autofilter.SortSearchResults(pages, search.title)
	return pages, nil
}

func premiumSearchKeyboard(result *autofilter.SearchResult, page int, username string, opts autofilter.ProcessFilesOptions, unlocked bool) [][]gotgbot.InlineKeyboardButton {
	title := "⭐ Premium Malayalam Muxed Files"
	if !unlocked {
		title = "🔒 Premium Malayalam Muxed Files"
	}
	rows := inlineRows{{action(title, "ignore")}}
	for _, f := range result.PremiumFiles[page] {
		rows = append(rows, premiumRow(f, result.ChatID, username, opts, unlocked))
	}
	footer := premiumAwareFooter(result, page)
	if len(result.Files) > 0 {
		target := fmt.Sprintf("navg|%s_0", result.UniqueId)
		if len(freeSeriesGroups(result)) > 0 {
			target = seriesLink(result.UniqueId, -1, 0)
		}
		rows = append(rows, []inlineButton{action("📂 Jump to Free Results", target)})
		// Next crosses the same boundary as Jump on the last premium page.
		if page+1 == len(result.PremiumFiles) {
			footer[len(footer)-1].CallbackData = target
		}
	}
	return append(rows, footer)
}

// Premium pages use negative callback indices, keeping the free page
// indices used by filters and selection intact.
func premiumAwareFooter(result *autofilter.SearchResult, position int) []gotgbot.InlineKeyboardButton {
	premiumCount := len(result.PremiumFiles)
	total := premiumCount + len(result.Files)
	callbackIndex := func(index int) int {
		if index < premiumCount {
			return -index - 1
		}
		return index - premiumCount
	}
	buttons := make([]gotgbot.InlineKeyboardButton, 0, 3)
	if position > 0 {
		buttons = append(buttons, backButton(result.UniqueId, callbackIndex(position-1)))
	}
	buttons = append(buttons, gotgbot.InlineKeyboardButton{Text: fmt.Sprintf("📑 𝗣𝗔𝗚𝗘 %d/%d", position+1, total), CallbackData: "ignore"})
	if position+1 < total {
		buttons = append(buttons, nextButton(result.UniqueId, callbackIndex(position+1)))
	}
	return buttons
}

type premiumButtonOptions struct {
	autofilter.ProcessFilesOptions
}

func (premiumButtonOptions) GetSizeButton() bool { return false }

// SearchPremiumFiles returns newest first. Keep the first matching download
// across the whole result, then rebuild the pages before sorting episodes.
// Never use button text here: Telegram labels omit details and round sizes.
func distinctPremiumPages(pages []autofilter.Files, perPage int) []autofilter.Files {
	type release struct {
		name, audio string
		bytes       int64
	}
	posts, ids := map[string]bool{}, map[string]bool{}
	releases := map[release]bool{}
	var out []autofilter.Files
	for _, page := range pages {
		for _, f := range page {
			link := strings.TrimSpace(f.MessageLink)
			id := strings.TrimSpace(f.FileId)
			if link != "" && posts[link] || id != "" && ids[id] {
				continue
			}
			name := normalizeDuplicateName(autofilter.UnbrandedName(sourceFileName(f.File)))
			if name != "" && f.FileSize > 0 {
				var tags []string
				for tag, active := range f.Audio {
					if active {
						tags = append(tags, tag)
					}
				}
				sort.Strings(tags)
				key := release{name, strings.Join(tags, ","), f.FileSize}
				if releases[key] {
					continue
				}
				releases[key] = true
			}
			if link != "" {
				posts[link] = true
			}
			if id != "" {
				ids[id] = true
			}
			if len(out) == 0 || len(out[len(out)-1]) >= perPage {
				out = append(out, autofilter.Files{})
			}
			out[len(out)-1] = append(out[len(out)-1], f)
		}
	}
	return out
}
