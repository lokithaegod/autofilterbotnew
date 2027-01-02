package core

import (
	"context"
	"regexp"
	"strconv"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

const versionGap int64 = 100 << 20 // Same units as FileSizeToString.
var resolutionToken = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(4320p?|2160p?|1440p?|1080[pi]?|720p?|576p?|480p?|360p?|8k|4k|uhd|fhd)(?:$|[^a-z0-9])`)

func movieResolution(name string) int {
	m := resolutionToken.FindStringSubmatch(name)
	if m == nil {
		return 0
	}
	switch v := strings.ToLower(m[1]); v {
	case "8k":
		return 4320
	case "4k", "uhd":
		return 2160
	case "fhd":
		return 1080
	default:
		n, _ := strconv.Atoi(strings.TrimRight(v, "pi"))
		return n
	}
}

func betterMovie(name string, size int64, other string, otherSize int64) bool {
	a, b := movieResolution(name), movieResolution(other)
	if a != b {
		return a > b
	}
	return size > otherSize
}

// Keep separate releases independent. An undated catalog entry can match any year.
type movieSizes map[string]map[int64]bool

func (p *importPlan) rememberMovie(key string, size int64) {
	year, _, _ := strings.Cut(key, "|")
	if p.sizes == nil {
		p.sizes = movieSizes{}
	}
	if p.sizes[year] == nil {
		p.sizes[year] = map[int64]bool{}
	}
	p.sizes[year][size] = true
}
func (p *importPlan) closeMovie(key string, size int64) bool {
	year, _, _ := strings.Cut(key, "|")
	for y, entries := range p.sizes {
		if y != "" && year != "" && year != y {
			continue
		}
		for old := range entries {
			if delta := size - old; delta > -versionGap && delta < versionGap {
				return true
			}
		}
	}
	return false
}

// Prefer the highest indexed resolution even if Telegram indexed another copy first.
func bestMovie(ctx context.Context, a mongo.AvailabilityAlert, first *model.File) *model.File {
	cur, err := _app.DB.SearchMovieCandidates(ctx, a.Title, a.Year, false)
	if err != nil {
		return first
	}
	defer cur.Close(ctx)
	best := first
	for cur.Next(ctx) {
		var candidate model.File
		if cur.Decode(&candidate) != nil {
			continue
		}
		if candidate.OriginalFileName == "" {
			candidate.OriginalFileName = candidate.FileName
		}
		if betterMovie(candidate.OriginalFileName, candidate.FileSize, best.OriginalFileName, best.FileSize) && matchesImport(candidate.OriginalFileName, a.Title, a.Year, "") && requestedMedia(a, &candidate) {
			best = &candidate
		}
	}
	return best
}

func movieReadyMessage(a mongo.AvailabilityAlert, f *model.File, username string, short bool) (string, [][]gotgbot.InlineKeyboardButton) {
	text, kb := readyMessage(a, f, username, short)
	kb[0][0].Text = "📥 Download"
	if r := movieResolution(f.OriginalFileName); r > 0 {
		kb[0][0].Text += " · " + strconv.Itoa(r) + "p"
	}
	if token := posterToken(importQuery(a.Title, a.Year, a.Audio)); token != "" {
		kb = append(kb, []gotgbot.InlineKeyboardButton{{Text: "🎬 All qualities", Style: "primary", Url: "https://t.me/" + username + "?start=" + token}})
	}
	return text, kb
}
