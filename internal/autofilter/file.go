package autofilter

import (
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"regexp"
	"strconv"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/format"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/shortener"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

// Ignore the channel prefix for sorting and labels only. Indexed names may
// have spaces in place of the original underscores and punctuation.
var cineBuddyPrefix = regexp.MustCompile(`(?i)^\s*\[?@?cine[ ._-]*budd[ ._-]*y(?:\]|[ ._-])[ ._-]*`)

// UnbrandedName extracts a title-first view for labels, sorting and suggestions.
func UnbrandedName(name string) string {
	return functions.DramaReleaseName(cineBuddyPrefix.ReplaceAllString(name, ""))
}

// Only render the verified Fringe abbreviation as a readable title.
// The indexed filename and Telegram file ID remain unchanged.
var fringeShortName = regexp.MustCompile(`(?i)^fri([._ -]+s[0-9]{1,2}[ ._-]*e[0-9]{1,3}(?:[^a-z0-9]|$))`)

func displayFileName(name string) string {
	name = UnbrandedName(name)
	if fringeShortName.MatchString(name) {
		return "Fringe" + name[3:]
	}
	return name
}

var seasonEpisodeLabel = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:s([0-9]{1,2})[ ._-]*e([0-9]{1,3})|([0-9]{1,2})x([0-9]{1,3}))(?:[^a-z0-9]|$)`)
var episodeOnlyLabel = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])e([0-9]{1,3})(?:[^a-z0-9]|$)`)

func episodeButtonCode(name string) string {
	if match := seasonEpisodeLabel.FindStringSubmatch(name); match != nil {
		season, episode := match[1], match[2]
		if season == "" {
			season, episode = match[3], match[4]
		}
		seasonNum, _ := strconv.Atoi(season)
		episodeNum, _ := strconv.Atoi(episode)
		return fmt.Sprintf("S%02dE%02d", seasonNum, episodeNum)
	}
	if match := episodeOnlyLabel.FindStringSubmatch(name); match != nil {
		episode, _ := strconv.Atoi(match[1])
		return fmt.Sprintf("E%02d", episode)
	}
	return ""
}

func (f File) episodeButtonText(text string) string {
	code := episodeButtonCode(f.OriginalFileName)
	if code == "" {
		code = episodeButtonCode(f.FileName)
	}
	if code == "" {
		return text
	}
	return code + " · " + text
}

// PremiumButtonText keeps release details in the delivery caption.
func (f File) PremiumButtonText() string {
	name := displayFileName(f.FileName)
	if name == "" {
		name = displayFileName(f.OriginalFileName)
	}
	loc := seasonEpisodeLabel.FindStringIndex(name)
	if loc == nil {
		loc = episodeOnlyLabel.FindStringIndex(name)
	}
	if loc != nil {
		title := strings.Trim(name[:loc[0]], " ._-")
		if title == "" {
			title = strings.Trim(name[loc[1]:], " ._-")
		}
		if title != "" {
			name = strings.NewReplacer(".", " ", "_", " ").Replace(title)
		}
	}
	return f.episodeButtonText(functions.FileSizeToString(f.FileSize) + " · " + strings.Join(strings.Fields(name), " "))
}

type Files []File

// File wraps model.File with some search result specific data.
type File struct {
	model.File
	Audio              map[string]bool `json:"audio,omitempty"`
	MalayalamSubTagged bool            `json:"malayalam_sub_tagged,omitempty"`
	// Indicates whether the file was selected from the selection menu.
	IsSelected bool `json:"selected,omitempty"`
}

// Process returns a slice of buttons to be used in message markup.
func (files Files) Process(chatId int64, botUsername string, opts ProcessFilesOptions) [][]gotgbot.InlineKeyboardButton {
	return ProcessFiles(files, chatId, botUsername, opts)
}

type ProcessFilesOptions interface {
	GetButtonTemplate() string
	GetSizeButton() bool
	GetShortener() shortener.Shortener
}

// ProcessFiles changes files into a keboard slice to be used as markup in a message.
func ProcessFiles(files Files, chatId int64, botUsername string, opts ProcessFilesOptions) [][]gotgbot.InlineKeyboardButton {
	var (
		hasShortener = opts.GetShortener().ApiKey != ""
		result       = make([][]gotgbot.InlineKeyboardButton, 0, len(files))
	)

	for _, f := range files {
		url := fmt.Sprintf("https://t.me/%s?start=%s", botUsername, URLData{
			FileUniqueId: f.UniqueId,
			ChatId:       chatId,
			HasShortener: hasShortener,
		}.Encode())
		size := functions.FileSizeToString(f.FileSize)
		displayName := displayFileName(f.FileName)
		var labels []string
		for _, code := range captiontags.AudioCodes {
			if f.Audio[code] {
				labels = append(labels, captiontags.LanguageLabel(code))
			}
		}
		audioPrefix := ""
		if len(labels) > 0 {
			audioPrefix = strings.Join(labels, ", ") + " · "
		}

		if opts.GetSizeButton() {
			result = append(result, []gotgbot.InlineKeyboardButton{{Text: f.episodeButtonText(audioPrefix + displayName), CallbackData: "fdetails|" + f.UniqueId}, {Text: size, Url: url}})
		} else {
			text := format.KeyValueFormat(opts.GetButtonTemplate(), map[string]string{
				"file_name": displayName,
				"file_size": size,
			})
			result = append(result, []gotgbot.InlineKeyboardButton{{Text: f.episodeButtonText(audioPrefix + text), Url: url}})
		}
	}

	return result
}

// SelectMenu returns a keyboard with to select files from.
func (files Files) SelectMenu(uniqueId string, pageIndex int) [][]gotgbot.InlineKeyboardButton {
	keyboard := make([][]gotgbot.InlineKeyboardButton, 0, len(files))

	for _, f := range files {
		keyboard = append(keyboard, []gotgbot.InlineKeyboardButton{{
			Text:         tick(f.IsSelected) + f.episodeButtonText(fmt.Sprintf("[%s] %s", functions.FileSizeToString(f.FileSize), displayFileName(f.FileName))),
			CallbackData: fmt.Sprintf("sel|%s_%d_%s", uniqueId, pageIndex, f.UniqueId),
		}})
	}

	return keyboard
}

// tick returns a tick symbol if val is true.
func tick(val bool) string {
	if val {
		return "✅ "
	}

	return ""
}
