package core

import (
	"fmt"
	"regexp"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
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

// Each cached page contains exactly one group. All, Select and pagination
// can then reuse the normal page indices without delivering hidden versions.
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
			n := min(per, len(items))
			pages = append(pages, items[:n:n])
			keys = append(keys, key)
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
		add("unknown")
	}
	add("multi")
	add("tam")
	for _, key := range captiontags.AudioCodes {
		add(key)
	}
	add("dub")
	add("unknown")
	add("other")
	for key := range buckets {
		add(key)
	}
	return pages, keys
}
func audioSectionName(code, original string) string {
	switch code {
	case "multi":
		return "🌐 Multi Audio"
	case "unknown":
		return "📁 Audio unknown"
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
	var rows inlineRows
	for i := 0; i < len(keys); {
		start, key, count := i, keys[i], 0
		for i < len(keys) && keys[i] == key {
			count += len(pages[i])
			i++
		}
		if key == keys[current] {
			continue
		}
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
	rows = append(rows, audioSwitches(r.Files, r.AudioSections, page, r.OriginalLanguage, func(i int) string { return fmt.Sprintf("navg|%s_%d", r.UniqueId, i) })...)
	rows = append(rows, downloadHelpButton())
	if len(r.PremiumFiles) > 0 {
		rows = append(rows, []inlineButton{action("⭐ Premium Malayalam Muxed Files", "navg|"+r.UniqueId+"_-1")})
	}
	// Navigation remains inside this audio section. Switches use absolute
	// cached page offsets so All and Select always refer to the visible files.
	first, last := page, page
	for first > 0 && r.AudioSections[first-1] == current {
		first--
	}
	for last+1 < len(r.AudioSections) && r.AudioSections[last+1] == current {
		last++
	}
	if last > first {
		var nav []inlineButton
		if page > first {
			nav = append(nav, backButton(r.UniqueId, page-1))
		}
		nav = append(nav, action(fmt.Sprintf("📄 Page %d/%d", page-first+1, last-first+1), "ignore"))
		if page < last {
			nav = append(nav, nextButton(r.UniqueId, page+1))
		}
		rows = append(rows, nav)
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
