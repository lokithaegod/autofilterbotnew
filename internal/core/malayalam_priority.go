package core

import (
	"slices"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
)

const (
	malayalamSubbedVideo = iota
	malayalamSubtitleFile
	otherSubtitlePriority
	remainingFilePriority
)

func malayalamSubtitlePriority(file autofilter.File, tagged bool) int {
	name := sourceFileName(file.File)
	tagged = tagged || file.MalayalamSubTagged
	if file.Caption != nil {
		tagged = tagged || captiontags.IsTagged(*file.Caption)
	}

	if isMovieSubtitleDocument(name) {
		if isManuallySuitableMalayalamFile(name, tagged) {
			return malayalamSubtitleFile
		}
		return otherSubtitlePriority
	}
	if canHaveMovieAudio(file.File) && (tagged || captiontags.IsTagged(name)) {
		return malayalamSubbedVideo
	}
	return otherSubtitlePriority
}

// Prioritize after episode ordering and before handing pages to the cache,
// so a hit from a later page can move to the first page.
func prioritizeMalayalamSubtitles(pages []autofilter.Files, findTags func([]string) (map[string]bool, error), originalLanguage ...string) error {
	files := slices.Concat(pages...)
	var unknown []string
	for _, file := range files {
		if file.UniqueId != "" && malayalamSubtitlePriority(file, false) == otherSubtitlePriority {
			unknown = append(unknown, file.UniqueId)
		}
	}
	tags, err := findTags(unknown)
	var ranked [remainingFilePriority + 1]autofilter.Files
	for _, file := range files {
		file.MalayalamSubTagged = file.MalayalamSubTagged || tags[file.UniqueId]
		priority := malayalamSubtitlePriority(file, false)
		if priority == otherSubtitlePriority && (len(originalLanguage) == 0 || !file.Audio[originalLanguage[0]]) {
			priority = remainingFilePriority
		}
		ranked[priority] = append(ranked[priority], file)
	}
	files = slices.Concat(ranked[:]...)
	for _, page := range pages {
		copy(page, files[:len(page)])
		files = files[len(page):]
	}
	return err
}
