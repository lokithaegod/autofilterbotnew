package autofilter

import (
	"regexp"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/captiontags"
)

var (
	mediaExt        = regexp.MustCompile(`(?i)\.(?:mkv|mp4|avi|mov|webm|m4v|ts|wmv|flv|mpg|mpeg)$`)
	promoLink       = regexp.MustCompile(`(?i)(?:https?://|www\.|(?:t|telegram)\.me/)[^\s\]()]+`)
	handle          = regexp.MustCompile(`@[a-zA-Z0-9_]+`)
	channelTag      = `(?:adcc|cc(?:[ ._-]*links)?|i[ ._-]*m[ ._-]*d[ ._-]*b|galaxy[ ._-]*rg(?:265)?|rg|drama[ ._-]*ost|mallu[ ._-]*movies|mm|team[ ._-]*goat|pahe(?:[ ._-]in)?|mkvcage|piro(?:[ ._-]*files)?|moviezday|lssjbroly|av[ ._-]*gallery(?:telegram)?|kmh|pfm|tatsa|yify|yts(?:[ ._-]*mx)?|cine[ ._-]*budd[ ._-]*y)`
	knownHandle     = regexp.MustCompile(`(?i)^@(?:` + channelTag + `)_+`)
	bracketTag      = regexp.MustCompile(`(?i)[\[(][ @]*(?:` + channelTag + `|galaxy|drama|ost)?[ ]*[\])]`)
	leadingTag      = regexp.MustCompile(`(?i)^(?:` + channelTag + `|(?:galaxy|drama|ost)[ ._]*[-|:])[ ._|:-]+`)
	trailingTag     = regexp.MustCompile(`(?i)[ ._|:-]+` + channelTag + `$`)
	labelSeparators = regexp.MustCompile(`[._|\[\]()]+`)
	labelYear       = regexp.MustCompile(`\s+((?:19|20)\d{2})\b`)
	qualityKey      = strings.NewReplacer(" ", "", "-", "")
	qualityToken    = regexp.MustCompile(`(?i)\b(?:br)?(?:360|480|540|576|720|1080|1440|2160|4320)p\b|\b(?:4k|8k|web[ ._-]?dl|web[ ._-]?rip|blu[ ._-]?ray|brrip|hdrip|bdrip|dvdrip|hdtv|hevc|x26[45]|h[ ._-]?26[45]|10[ ._-]?bit|hdr10|hdr|remux)\b`)
)

// ButtonTitle cleans display text only. Keep punctuation in the original until
// handles and links have been removed. Never use this for indexing or grouping.
func ButtonTitle(name string) string {
	name = mediaExt.ReplaceAllString(strings.TrimSpace(name), "")
	name = promoLink.ReplaceAllString(name, " ")
	name = displayFileName(strings.Trim(name, " ._-"))
	name = strings.TrimPrefix(name, "@CC Links ")
	name = bracketTag.ReplaceAllString(name, " ")
	name = knownHandle.ReplaceAllString(strings.TrimSpace(name), "")
	name = handle.ReplaceAllString(name, " ")
	name = strings.Trim(name, " ._|:-[]()")
	for {
		next := trailingTag.ReplaceAllString(leadingTag.ReplaceAllString(name, ""), "")
		if next == name || next == "" {
			break
		}
		name = next
	}
	if strings.HasSuffix(strings.ToLower(name), ".srt") {
		return name
	}
	name = labelSeparators.ReplaceAllString(name, " ")
	return strings.Join(strings.Fields(strings.Trim(name, " -:")), " ")
}

func (f File) buttonName() string {
	// Indexed filenames lose @, brackets and hyphens.
	raw := f.OriginalFileName
	if raw == "" {
		raw = f.FileName
	}
	name := ButtonTitle(raw)
	if name == "" {
		name = ButtonTitle(f.FileName)
	}
	if name == "" {
		return "File"
	}
	if strings.HasSuffix(strings.ToLower(raw), ".srt") {
		return name
	}
	if loc := seasonEpisodeLabel.FindStringIndex(name); loc != nil {
		prefix := name[:loc[0]]
		if key := parseEpisode(name); key.valid {
			prefix = seriesTitlePrefix(prefix, key.episode)
		}
		name = strings.TrimSpace(prefix + " " + name[loc[1]:])
	} else if loc := episodeOnlyLabel.FindStringIndex(name); loc != nil {
		name = strings.TrimSpace(name[:loc[0]] + " " + name[loc[1]:])
	}
	title := name
	if i := qualityToken.FindStringIndex(name); i != nil && i[0] > 0 {
		title = name[:i[0]]
	}
	if m := labelYear.FindStringSubmatchIndex(title); m != nil {
		suffix := strings.TrimSpace(title[m[1]:])
		title = strings.TrimSpace(title[:m[0]]) + " (" + title[m[2]:m[3]] + ")"
		if suffix != "" && captiontags.LanguageCode(suffix) == "" && !strings.EqualFold(suffix, "AMZN") && !strings.EqualFold(suffix, "NF") && !strings.EqualFold(suffix, "HQ") {
			title += " " + suffix
		}
	}
	title = strings.Trim(title, " -")
	if title == "" {
		title = "File"
	}
	var details []string
	seen := map[string]bool{}
	for _, value := range qualityToken.FindAllString(name, -1) {
		key := strings.ToLower(qualityKey.Replace(value))
		if !seen[key] {
			details = append(details, value)
			seen[key] = true
		}
	}
	if len(details) > 0 && title != name {
		title += " · " + strings.Join(details, " ")
	}
	return title
}

func (f File) buttonAudio() string {
	var labels []string
	for _, code := range captiontags.AudioCodes {
		if f.Audio[code] {
			labels = append(labels, captiontags.LanguageLabel(code))
		}
	}
	if len(labels) == 0 {
		return ""
	}
	return strings.Join(labels, ", ") + " · "
}

// Release markers after the quality are often omitted from compact buttons.
// Keep them when comparing same-size copies with different uploader suffixes.
var editionMarkers = regexp.MustCompile(`(?i)\b(?:extended|unrated|theatrical|director[s]?|cut|remastered|uncut|censored|uncensored|imax|special|edition|part\s*\d+|proper|repack|dv|dolby|vision|atmos|dts|aac|ac3|eac3|ddp?|flac|opus|truehd|[257] [01]|[268]ch|[a-z]*subs?|subtitles?|dubbed|dub|[0-9]+kbps|[0-9]+bit|av1|vp9)\b`)

// RegularReleaseName also reports whether the file is a dated non-episode.
// Preserve the complete name for episodes and files with no quality marker.
func (f File) RegularReleaseName() (string, string, bool) {
	raw := f.OriginalFileName
	if raw == "" {
		raw = f.FileName
	}
	raw = strings.TrimSpace(raw)
	ext := strings.ToLower(mediaExt.FindString(raw))
	name := ButtonTitle(raw)
	dated := !IsEpisode(raw) && !IsEpisode(f.FileName) && labelYear.MatchString(name)
	if dated && qualityToken.MatchString(name) {
		name = f.buttonName() + " " + strings.Join(editionMarkers.FindAllString(name, -1), " ")
	}
	return name, ext, dated
}
