package core

import (
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

type inlineButton = gotgbot.InlineKeyboardButton
type inlineRows = [][]gotgbot.InlineKeyboardButton

func action(text, data string) inlineButton { return inlineButton{Text: text, CallbackData: data} }

func shortText(s string, n int) string {
	r := []rune(s)
	if len(r) > n {
		return string(r[:n-1]) + "…"
	}
	return s
}

type seasonKey struct {
	title  string
	number int
}
type seasonEntry struct {
	file    autofilter.File
	episode int
}
type seasonGroup struct {
	seasonKey
	entries  []seasonEntry
	episodes map[int]bool
}

// Only admin reports and episode alerts combine both sections.
func freeSeriesGroups(r *autofilter.SearchResult) []seasonGroup {
	return seriesGroups(&autofilter.SearchResult{Files: r.Files})
}

func seriesGroups(r *autofilter.SearchResult) []seasonGroup {
	groups, _ := splitSeriesResults(r.PremiumFiles, r.Files)
	return groups
}

// Only regular search pages are passed here for user-facing menus.
func splitSeriesResults(sections ...[]autofilter.Files) ([]seasonGroup, autofilter.Files) {
	var movies autofilter.Files
	var out []seasonGroup
	idx := map[seasonKey]int{}
	for _, pages := range sections {
		for _, page := range pages {
			for _, f := range page {
				if !canHaveMovieAudio(f.File) || isSubtitleFile(f.FileName) {
					continue
				}
				title, s, e, ok := autofilter.EpisodeInfo(f.FileName)
				if !ok {
					if !autofilter.IsEpisode(f.FileName) {
						movies = append(movies, f)
					}
					continue
				}
				key := seasonKey{title, s}
				j, exists := idx[key]
				if !exists {
					j = len(out)
					idx[key] = j
					out = append(out, seasonGroup{seasonKey: key, episodes: map[int]bool{}})
				}
				out[j].entries = append(out[j].entries, seasonEntry{f, e})
				out[j].episodes[e] = true
			}
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].title != out[j].title {
			return out[i].title < out[j].title
		}
		return out[i].number < out[j].number
	})
	for _, g := range out {
		sort.SliceStable(g.entries, func(i, j int) bool { return g.entries[i].episode < g.entries[j].episode })
	}
	return out, movies
}

func seriesLink(id string, group, page int) string {
	return fmt.Sprintf("series|%s|%d|%d", id, group, page)
}

func followSeriesRow(id string, group int) []inlineButton {
	return []inlineButton{action("🔔 Follow series", fmt.Sprintf("followtv|%s|%d", id, group))}
}

func seasonsRow(id string) []inlineButton {
	return []inlineButton{action("📺 Seasons", seriesLink(id, -1, 0))}
}

// Negative groups route the season overview (-1) and its movie pager (-2).
const regularMovieGroup = -2
const regularMoviePageSize = 10

func regularMovieRows(r *autofilter.SearchResult, movies autofilter.Files, page int, username string, opts autofilter.ProcessFilesOptions) inlineRows {
	per := regularMoviePageSize
	if cfg, ok := opts.(interface{ GetMaxPerPage() int }); ok {
		per = cfg.GetMaxPerPage()
	}
	pages, keys := audioPages([]autofilter.Files{movies}, r.OriginalLanguage, "", per)
	total := len(pages)
	if page < 0 || page >= total {
		return nil
	}
	label := fmt.Sprintf("🎬 Normal Files · %d", len(movies))
	if keys[page] != "unknown" && keys[page] != "mixed" {
		label = audioSectionName(keys[page], r.OriginalLanguage) + " 👇"
	}
	rows := inlineRows{{action(label, "ignore")}}
	rows = append(rows, pages[page].Process(r.ChatID, username, opts)...)
	rows = append(rows, audioSwitches(pages, keys, page, r.OriginalLanguage, func(i int) string { return seriesLink(r.UniqueId, regularMovieGroup, i) })...)
	if total > 1 {
		var nav []inlineButton
		if page > 0 {
			nav = append(nav, action("‹ Back", seriesLink(r.UniqueId, regularMovieGroup, page-1)))
		}
		nav = append(nav, action(fmt.Sprintf("Movies %d/%d", page+1, total), "ignore"))
		if page+1 < total {
			nav = append(nav, action("Next ›", seriesLink(r.UniqueId, regularMovieGroup, page+1)))
		}
		rows = append(rows, nav)
	}
	return rows
}

func seriesKeyboard(r *autofilter.SearchResult, group, page int, username string, opts autofilter.ProcessFilesOptions) inlineRows {
	groups, movies := splitSeriesResults(r.Files)
	moviePage := 0
	if group == regularMovieGroup {
		if page < 0 || len(movies) == 0 {
			return nil
		}
		moviePage = page
		group, page = -1, 0
	}
	if group < -1 || group >= len(groups) || page < 0 {
		return nil
	}
	// A single season needs no picker. Preserve the overview's movie rows
	// and keep episode pagination separate from movie pagination.
	single := len(groups) == 1
	if single && group == -1 {
		group = 0
	}
	count := len(groups)
	if group >= 0 {
		count = len(groups[group].entries)
	}
	const per = 8
	if count == 0 || page > (count-1)/per {
		return nil
	}
	rows := inlineRows{}
	if group >= 0 && !single {
		g := groups[group]
		rows = append(rows, []inlineButton{action(fmt.Sprintf("📺 %s · S%02d", shortText(autofilter.ButtonTitle(g.title), 36), g.number), "ignore")})
	}
	for i := page * per; i < min(count, (page+1)*per); i++ {
		if group < 0 {
			g := groups[i]
			label := fmt.Sprintf("Season %02d · %d episodes", g.number, len(g.episodes))
			if len(g.episodes) == 1 {
				label = fmt.Sprintf("Season %02d · 1 episode", g.number)
			}
			if groups[0].title != groups[len(groups)-1].title {
				label = shortText(autofilter.ButtonTitle(g.title), 25) + " · " + label
			}
			rows = append(rows, []inlineButton{action(label, seriesLink(r.UniqueId, i, 0))})
		} else {
			item := groups[group].entries[i]
			rows = append(rows, autofilter.Files{item.file}.Process(r.ChatID, username, opts)...)
		}
	}
	var nav []inlineButton
	if page > 0 {
		nav = append(nav, action("‹ Back", seriesLink(r.UniqueId, group, page-1)))
	}
	if (page+1)*per < count {
		nav = append(nav, action("Next ›", seriesLink(r.UniqueId, group, page+1)))
	}
	if len(nav) > 0 {
		rows = append(rows, nav)
	}
	if group >= 0 && !single {
		rows = append(rows, seasonsRow(r.UniqueId))
	} else if len(movies) > 0 {
		extra := regularMovieRows(r, movies, moviePage, username, opts)
		if extra == nil {
			return nil
		}
		rows = append(rows, extra...)
	}
	if r.ChatID == r.FromUser && (group >= 0 || groups[0].title == groups[len(groups)-1].title) {
		rows = append(rows, followSeriesRow(r.UniqueId, max(group, 0)))
	}
	if len(r.PremiumFiles) > 0 {
		rows = append(rows, []inlineButton{action("⭐ Premium Malayalam Muxed Files", "navg|"+r.UniqueId+"_-1")})
	}
	if len(r.Files) > 0 {
		rows = append(rows, []inlineButton{action("📂 All free files & filters", "navg|"+r.UniqueId+"_0")})
	}
	return rows
}

func premiumRow(f autofilter.File, chat int64, user string, opts autofilter.ProcessFilesOptions, unlocked bool) []inlineButton {
	row := autofilter.Files{f}.Process(chat, user, premiumButtonOptions{opts})[0]
	row[0].Text = f.PremiumButtonText()
	if !unlocked {
		row[0].Text = "🔒 " + row[0].Text
	}
	return row
}

var previewQuality = regexp.MustCompile(`(?i)\b(2160p|1080p|720p|480p|360p|4k)\b`)

func premiumInfo(f autofilter.File) string {
	q := previewQuality.FindString(strings.ReplaceAll(f.FileName, "_", " "))
	if q == "" {
		q = "Unknown"
	}
	var languages []string
	for _, v := range captiontags.AudioCodes {
		if f.Audio[v] {
			languages = append(languages, captiontags.LanguageLabel(v))
		}
	}
	if len(languages) == 0 {
		languages = []string{"Unknown"}
	}
	return shortText(fmt.Sprintf("⭐ %s\nQuality: %s\nAudio: %s\nMalayalam subtitles: Muxed\nVerified supporters only", shortText(f.PremiumButtonText(), 66), q, shortText(strings.Join(languages, ", "), 38)), 195)
}

func seriesCallback(bot *gotgbot.Bot, ctx *ext.Context) error {
	c := ctx.CallbackQuery
	alert := func(t string) error {
		_, e := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: t, ShowAlert: true})
		return e
	}
	a := strings.Split(c.Data, "|")
	if c.Message == nil || len(a) < 3 {
		return alert("Search again.")
	}
	r, ok, err := _app.Cache.Autofilter.Get(a[1])
	if err != nil || !ok || r.FromUser != c.From.Id || r.ChatID != c.Message.GetChat().Id {
		return alert("Please run your own search again.")
	}
	i, e := strconv.Atoi(a[2])
	if e != nil {
		return alert("Invalid selection.")
	}
	if a[0] == "followtv" {
		groups := freeSeriesGroups(r)
		if i < 0 || i >= len(groups) || c.Message.GetChat().Type != "private" {
			return alert("Follow in private chat.")
		}
		_, _ = c.Answer(bot, nil)
		return followSeries(bot, c.From.Id, groups[i].title)
	}
	if len(a) != 4 {
		return alert("Invalid selection.")
	}
	j, e := strconv.Atoi(a[3])
	if e != nil || j < 0 {
		return alert("Invalid page.")
	}
	if a[0] == "muxinfo" {
		if i < 0 || i >= len(r.PremiumFiles) || j >= len(r.PremiumFiles[i]) {
			return alert("File unavailable.")
		}
		return alert(premiumInfo(r.PremiumFiles[i][j]))
	}
	rows := seriesKeyboard(r, i, j, bot.Username, _app.Config)
	if rows == nil {
		return alert("Page unavailable.")
	}
	_, _ = c.Answer(bot, nil)
	_, _, err = c.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}})
	return err
}
