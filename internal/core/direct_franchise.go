package core

import (
	"regexp"
	"slices"
	"strconv"
	"strings"

	"golang.org/x/text/cases"
	"golang.org/x/text/language"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

var harryPotterName = regexp.MustCompile(`\bharry\s+potter\b`)
var harryPotterNumber = regexp.MustCompile(`\bharry potter (?:part )?0?([1-8])(?: (?:part )?([12]))?\b`)
var harryPotterYear = regexp.MustCompile(`\b(2001|2002|2004|2005|2007|2009|2010|2011)\b`)
var franchiseSeparators = regexp.MustCompile(`[^a-z0-9]+`)
var franchiseResolution = regexp.MustCompile(`\b(360p|480p|540p|576p|720p|1080p|1440p|2160p|2k|4k|8k)\b`)

func harryPotterPart(name string) (part int, matched bool) {
	name = strings.TrimSpace(franchiseSeparators.ReplaceAllString(strings.ToLower(name), " "))
	if !harryPotterName.MatchString(name) {
		return 0, false
	}
	switch {
	case strings.Contains(name, "anniversary"), strings.Contains(name, "return to hogwarts"), strings.Contains(name, "collection"):
		return 9, true
	case strings.Contains(name, "sorcerer s stone"), strings.Contains(name, "sorcerers stone"), strings.Contains(name, "philosopher s stone"), strings.Contains(name, "philosophers stone"):
		return 1, true
	case strings.Contains(name, "chamber of secrets"):
		return 2, true
	case strings.Contains(name, "prisoner of azkaban"):
		return 3, true
	case strings.Contains(name, "goblet of fire"):
		return 4, true
	case strings.Contains(name, "order of the phoenix"):
		return 5, true
	case strings.Contains(name, "half blood prince"):
		return 6, true
	case strings.Contains(name, "deathly hallows"):
		if strings.Contains(name, "part 2") || strings.Contains(name, "part ii") || harryPotterYear.FindString(name) == "2011" {
			return 8, true
		}
		if strings.Contains(name, "part 1") || strings.Contains(name, "part i") || harryPotterYear.FindString(name) == "2010" {
			return 7, true
		}
	}
	if m := harryPotterNumber.FindStringSubmatch(name); len(m) != 0 {
		if m[1] == "7" && m[2] == "2" {
			return 8, true
		}
		part, _ := strconv.Atoi(m[1])
		return part, true
	}
	switch harryPotterYear.FindString(name) {
	case "2001":
		return 1, true
	case "2002":
		return 2, true
	case "2004":
		return 3, true
	case "2005":
		return 4, true
	case "2007":
		return 5, true
	case "2009":
		return 6, true
	case "2010":
		return 7, true
	case "2011":
		return 8, true
	}
	return 9, true
}

func franchiseFileQuality(name string) int {
	normalized := franchiseSeparators.ReplaceAllString(strings.ToLower(name), " ")
	switch resolution := franchiseResolution.FindString(normalized); resolution {
	case "2k":
		return 1440
	case "4k":
		return 2160
	case "8k":
		return 4320
	case "":
		return 9999
	default:
		value, _ := strconv.Atoi(strings.TrimSuffix(resolution, "p"))
		return value
	}
}

type directFranchiseEntry struct {
	file    autofilter.File
	part    int
	quality int
}

// organizeDirectFranchise leaves mixed and unrelated searches in their existing order.
func organizeDirectFranchise(files autofilter.Files) []directFranchiseEntry {
	if len(files) == 0 {
		return nil
	}
	entries := make([]directFranchiseEntry, 0, len(files))
	for _, file := range files {
		name := sourceFileName(file.File)
		part, ok := harryPotterPart(name)
		if !ok {
			part, ok = harryPotterPart(file.FileName)
		}
		if !ok {
			part = 10
		}
		entries = append(entries, directFranchiseEntry{file: file, part: part, quality: franchiseFileQuality(name)})
	}
	// A franchise should account for most of this result set.
	recognized := 0
	for _, entry := range entries {
		if entry.part < 10 {
			recognized++
		}
	}
	if recognized == 0 || recognized*2 <= len(entries) {
		return nil
	}
	sortFranchiseEntries(entries)
	return entries
}

var numberedFilm = regexp.MustCompile(`^(?:(part|chapter|volume|vol) )?([0-9]{1,2}|viii|vii|vi|iv|iii|ii|ix|i|v|x)(?: |$)`)
var unnumberedFilm = regexp.MustCompile(`^(?:19[0-9]{2}|20[0-9]{2}|[0-9]{3,4}p|[248]k|bluray|webrip|web|hdrip|mkv|mp4)(?: |$)`)
var filmTitleSeparators = regexp.MustCompile(`[^\pL\pN]+`)

type numberedFranchise struct {
	title      string
	normalized string
}

func normalizeFilmTitle(value string) string {
	return strings.TrimSpace(filmTitleSeparators.ReplaceAllString(strings.ToLower(value), " "))
}

// transformersPart resolves titles that are usually released without a number.
func transformersPart(name string) int {
	if strings.Contains(name, "bumblebee") && strings.Contains(name, "2018") {
		return 6
	}
	if !strings.Contains(" "+name+" ", " transformers ") {
		return 0
	}
	switch {
	case strings.Contains(name, "revenge of the fallen"):
		return 2
	case strings.Contains(name, "dark of the moon"):
		return 3
	case strings.Contains(name, "age of extinction"):
		return 4
	case strings.Contains(name, "the last knight"):
		return 5
	case strings.Contains(name, "rise of the beasts"):
		return 7
	case strings.Contains(name, "transformers one"):
		return 8
	}
	return 0
}

func hasMixedMovieFranchise(query string, pages []autofilter.Files) bool {
	var movies autofilter.Files
	for _, page := range pages {
		for _, file := range page {
			if !autofilter.IsEpisode(sourceFileName(file.File)) {
				movies = append(movies, file)
			}
		}
	}
	return findNumberedFranchise(query, movies, nil).title != ""
}

func (f numberedFranchise) part(name string) int {
	normalized := normalizeFilmTitle(name)
	if f.normalized == "transformers" {
		if part := transformersPart(normalized); part > 0 {
			return part
		}
	}
	// Surround the title with spaces so short titles never match inside a word.
	_, suffix, found := strings.Cut(" "+normalized+" ", " "+f.normalized+" ")
	if !found {
		return 0
	}
	suffix = strings.TrimSpace(suffix)
	if unnumberedFilm.MatchString(suffix) || suffix == "" {
		return 1
	}
	m := numberedFilm.FindStringSubmatch(suffix)
	if len(m) == 0 {
		return 0
	}
	if number, err := strconv.Atoi(m[2]); err == nil && number > 0 {
		return number
	}
	roman := []string{"", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}
	return max(0, slices.Index(roman, m[2]))
}

func (f numberedFranchise) filePart(file autofilter.File) int {
	part := f.part(sourceFileName(file.File))
	if part == 0 {
		part = f.part(file.FileName)
	}
	return part
}

func findNumberedFranchise(query string, regular, tamil autofilter.Files) numberedFranchise {
	title := normalizeFilmTitle(query)
	if title == "" {
		return numberedFranchise{}
	}
	f := numberedFranchise{title: cases.Title(language.Und).String(title), normalized: title}
	var parts [100]bool
	var recognized, total, distinct int
	for _, files := range []autofilter.Files{regular, tamil} {
		for _, file := range files {
			total++
			if part := f.filePart(file); part > 0 {
				recognized++
				if !parts[part] {
					parts[part] = true
					distinct++
				}
			}
		}
	}
	if distinct < 2 || recognized*2 <= total {
		return numberedFranchise{}
	}
	return f
}

func (f numberedFranchise) entries(files autofilter.Files) []directFranchiseEntry {
	if f.title == "" {
		return nil
	}
	entries := make([]directFranchiseEntry, 0, len(files))
	for _, file := range files {
		part := f.filePart(file)
		if part == 0 {
			part = 100
		}
		entries = append(entries, directFranchiseEntry{file: file, part: part, quality: franchiseFileQuality(sourceFileName(file.File))})
	}
	sortFranchiseEntries(entries)
	return entries
}

func sortFranchiseEntries(entries []directFranchiseEntry) {
	slices.SortStableFunc(entries, func(a, b directFranchiseEntry) int {
		if a.part != b.part {
			return a.part - b.part
		}
		return a.quality - b.quality
	})
}
