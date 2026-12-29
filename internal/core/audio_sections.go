package core

import (
	"fmt"
	"math"
	"regexp"
	"sort"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/functions"
)

var multipleAudio = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:dual|multi|multiple|triple)[ ._-]*(?:audios?|audio[ ._-]*tracks?)(?:[^a-z0-9]|$)`)
var explicitDub = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:dubbed|dub)(?:[^a-z0-9]|$)`)

func movieAudioKey(f autofilter.File) string {
	name := sourceFileName(f.File)
	if !canHaveMovieAudio(f.File) {
		return "other"
	}
	audio := f.Audio
	if audio == nil {
		audio = detectedAudio(f.File, false)
	}
	code := ""
	for lang, on := range audio {
		if !on {
			continue
		}
		if code != "" {
			return "multi"
		}
		code = lang
	}
	if multipleAudio.MatchString(name) || f.Caption != nil && multipleAudio.MatchString(*f.Caption) {
		return "multi"
	}
	if code != "" {
		return code
	}

	if explicitDub.MatchString(name) {
		return "dub"
	}
	return "unknown"
}

// Match Telegram's two-decimal MB display. GB labels can hide differences
// of several megabytes, so keep those and smaller non-MB files exact.
func regularSizeBucket(bytes int64) int64 {
	if bytes > 1<<20 && bytes <= 1<<30 {
		return -int64(math.RoundToEven(float64(bytes) * 100 / (1 << 20)))
	}
	return bytes
}

// Filter only the search copy. Require matching title and release details,
// and retain byte precision for episodes and titles without a year.
func distinctRegularPages(files []autofilter.Files, per int) []autofilter.Files {
	if per < 1 {
		per = 10
	}
	type release struct {
		name, audio string
		size        int64
		sub         bool
	}
	// Most releases have unique displayed sizes. Skip filename and audio parsing for them.
	sizes := map[int64]int{}
	for _, page := range files {
		for _, f := range page {
			if f.FileSize > 0 {
				sizes[regularSizeBucket(f.FileSize)]++
			}
		}
	}
	seen := map[release]map[string]bool{}
	ids, posts, media := map[string]bool{}, map[string]bool{}, map[string]bool{}
	var out []autofilter.Files
	for _, page := range files {
		for _, f := range page {
			if ids[f.UniqueId] || posts[f.MessageLink] || media[f.FileId] {
				continue
			}
			if f.UniqueId != "" {
				ids[f.UniqueId] = true
			}
			if f.MessageLink != "" {
				posts[f.MessageLink] = true
			}
			if f.FileId != "" {
				media[f.FileId] = true
			}
			if size := regularSizeBucket(f.FileSize); sizes[size] > 1 {
				name, ext, dated := f.RegularReleaseName()
				if !dated {
					size = f.FileSize
				}
				name = normalizeDuplicateName(name)
				if name != "" {
					audio := f.Audio
					if audio == nil {
						audio = detectedAudio(f.File, false)
					}
					var tags []string
					for code, on := range audio {
						if on {
							tags = append(tags, code)
						}
					}
					sort.Strings(tags)
					f.Audio = audio
					key := release{
						name: name, audio: movieAudioKey(f) + ":" + strings.Join(tags, ","),
						size: size, sub: f.MalayalamSubTagged,
					}
					containers := seen[key]
					if containers == nil {
						containers = map[string]bool{}
						seen[key] = containers
					}
					// Older index entries can lack a container. Never collapse two
					// known different containers through an unlabelled third copy.
					if containers[ext] || (ext == "" && len(containers) > 0) {
						continue
					}
					if containers[""] {
						delete(containers, "")
						containers[ext] = true
						continue
					}
					containers[ext] = true
				}
			}
			if len(out) == 0 || len(out[len(out)-1]) == per {
				out = append(out, autofilter.Files{})
			}
			out[len(out)-1] = append(out[len(out)-1], f)
		}
	}
	return out
}

// Keep language order but share page capacity between consecutive groups.
func audioPages(files []autofilter.Files, original, requested string, per int) ([]autofilter.Files, []string) {
	if per < 1 {
		per = 10
	}
	buckets := map[string]autofilter.Files{}
	for _, p := range files {
		for _, f := range p {
			key := movieAudioKey(f)
			buckets[key] = append(buckets[key], f)
		}
	}
	var pages []autofilter.Files
	var keys []string
	add := func(key string) {
		items := buckets[key]
		delete(buckets, key)
		for len(items) > 0 {
			if len(pages) == 0 || len(pages[len(pages)-1]) == per {
				pages = append(pages, autofilter.Files{})
				keys = append(keys, key)
			}
			i := len(pages) - 1
			if keys[i] != key {
				keys[i] = "mixed"
			}
			n := min(per-len(pages[i]), len(items))
			pages[i] = append(pages[i], items[:n]...)
			items = items[n:]
		}
	}
	add(requested)
	add(original)
	if original == "" {
		// Fall back to named, single-language releases without assuming an original.
		for _, lang := range captiontags.AudioCodes {
			if lang != "tam" {
				add(lang)
			}
		}
	}
	add("unknown")
	add("multi")
	add("tam")
	for _, key := range captiontags.AudioCodes {
		add(key)
	}
	add("dub")
	add("other")
	var remaining []string
	for key := range buckets {
		remaining = append(remaining, key)
	}
	sort.Strings(remaining)
	for _, key := range remaining {
		add(key)
	}
	return pages, keys
}

func audioSectionName(code, original string) string {
	switch code {
	case "multi":
		return "🌐 Multi Audio"
	case "mixed", "unknown":
		return "🎬 Normal Files"
	case "other":
		return "📁 Other files"
	case "dub":
		return "🎙 Dubbed"
	}
	flags := map[string]string{"kor": "🇰🇷", "tam": "🇮🇳", "mal": "🇮🇳", "kan": "🇮🇳", "tel": "🇮🇳", "hin": "🇮🇳", "eng": "🇬🇧", "jpn": "🇯🇵", "fra": "🇫🇷", "spa": "🇪🇸", "zho": "🇨🇳", "cmn": "🇨🇳", "deu": "🇩🇪", "ita": "🇮🇹", "rus": "🇷🇺"}
	flag := flags[code]
	if flag == "" {
		flag = "🌐"
	}
	label := flag + " " + captiontags.LanguageLabel(code)
	if code == original {
		return label + " Language Files"
	}
	if original != "" || code == "tam" {
		return label + " Dubbed"
	}
	return label + " Audio"
}

func audioSwitches(pages []autofilter.Files, keys []string, current int, original string, link func(int) string) inlineRows {
	if len(pages) < 2 || len(pages[current]) < len(pages[0]) {
		return nil
	}
	var rows inlineRows
	var order []string
	starts, counts := map[string]int{}, map[string]int{}
	visible := map[string]bool{}
	for i, page := range pages {
		for _, f := range page {
			key := keys[i]
			if key == "mixed" {
				key = movieAudioKey(f)
			}
			if key == "unknown" {
				continue
			}
			if counts[key] == 0 {
				order = append(order, key)
				starts[key] = i
			}
			counts[key]++
			if i == current {
				visible[key] = true
			}
		}
	}
	for _, key := range order {
		if visible[key] {
			continue
		}
		start, count := starts[key], counts[key]
		b := action(fmt.Sprintf("%s · %d", audioSectionName(key, original), count), link(start))
		b.Style = "primary"
		rows = append(rows, []inlineButton{b})
	}
	return rows
}

func movieAudioKeyboard(r *autofilter.SearchResult, page int, username string, opts autofilter.ProcessFilesOptions) inlineRows {
	current := r.AudioSections[page]
	header := action(audioSectionName(current, r.OriginalLanguage)+" 👇", "ignore")
	header.Style = "primary"
	rows := inlineRows{{action("🎬 Movie cards", cardsCallback(r.UniqueId, 0))}, headerRow(r.UniqueId, page)}
	rows = append(rows, filterButtons(r.UniqueId)...)
	rows = append(rows, []inlineButton{header})
	rows = append(rows, r.Files[page].Process(r.ChatID, username, opts)...)
	for _, f := range r.Files[page] {
		if len(r.Alternates[f.UniqueId]) > 0 {
			rows = append(rows, []inlineButton{action("📂 Alternate downloads", alternateLink(r.UniqueId, page, 0))})
			break
		}
	}
	rows = append(rows, audioSwitches(r.Files, r.AudioSections, page, r.OriginalLanguage, func(i int) string { return fmt.Sprintf("navg|%s_%d", r.UniqueId, i) })...)
	rows = append(rows, downloadHelpButton())
	if len(r.PremiumFiles) > 0 {
		rows = append(rows, []inlineButton{action("⭐ Premium Malayalam Muxed Files", "navg|"+r.UniqueId+"_-1")})
	}
	if len(r.Files) > 1 {
		rows = append(rows, footerRow(r.UniqueId, page, len(r.Files)))
	}
	return rows
}

// Leave numbered franchise collections in their existing part-by-part view.
func useMovieAudioPages(title string, files []autofilter.Files) bool {
	if len(files) == 0 || hasEpisodes(files) {
		return false
	}
	var all autofilter.Files
	for _, p := range files {
		all = append(all, p...)
	}
	return organizeDirectFranchise(all) == nil && findNumberedFranchise(title, all, nil).title == ""
}

// Group presentation collisions separately from release identity. The compact
// label includes the same audio, formatted size and title as a regular row.
// Keep the other URLs out of All/Select but available through the page menu.
func groupMovieButtons(pages []autofilter.Files) ([]autofilter.Files, map[string]autofilter.Files) {
	// Only render full names for files that share a displayed size.
	sizes := map[string]int{}
	for _, page := range pages {
		for _, f := range page {
			sizes[functions.FileSizeToString(f.FileSize)]++
		}
	}
	first := map[string]string{}
	var others map[string]autofilter.Files
	var visible autofilter.Files
	for _, page := range pages {
		for _, f := range page {
			if f.FileSize > 0 && f.UniqueId != "" && sizes[functions.FileSizeToString(f.FileSize)] > 1 {
				key := strings.ToLower(strings.Join(strings.Fields(f.PremiumButtonText()), " "))
				if id, ok := first[key]; ok {
					if others == nil {
						others = map[string]autofilter.Files{}
					}
					others[id] = append(others[id], f)
					continue
				}
				first[key] = f.UniqueId
			}
			visible = append(visible, f)
		}
	}
	return []autofilter.Files{visible}, others
}

func alternateLink(id string, page, offset int) string {
	return fmt.Sprintf("navg|%s_%d_alt_%d", id, page, offset)
}

func alternateKeyboard(r *autofilter.SearchResult, page, offset int, username string, opts autofilter.ProcessFilesOptions) inlineRows {
	const limit = 10
	if page < 0 || page >= len(r.Files) || offset < 0 || offset%limit != 0 {
		return nil
	}
	var files autofilter.Files
	for _, f := range r.Files[page] {
		files = append(files, r.Alternates[f.UniqueId]...)
	}
	if offset >= len(files) {
		return nil
	}
	end := min(offset+limit, len(files))
	rows := files[offset:end].Process(r.ChatID, username, opts)
	for i, row := range rows {
		f := files[offset+i]
		_, ext, _ := f.RegularReleaseName()
		row[0].Text = fmt.Sprintf("%d %s · %s", offset+i+1, strings.ToUpper(strings.TrimPrefix(ext, ".")), row[0].Text)
	}
	var nav []inlineButton
	if offset > 0 {
		nav = append(nav, action("‹ Prev", alternateLink(r.UniqueId, page, offset-limit)))
	}
	nav = append(nav, action("Back to results", fmt.Sprintf("navg|%s_%d", r.UniqueId, page)))
	if end < len(files) {
		nav = append(nav, action("Next ›", alternateLink(r.UniqueId, page, end)))
	}
	return append(rows, nav)
}
