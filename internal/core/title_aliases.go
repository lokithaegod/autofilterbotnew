package core

import (
	"errors"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/functions"
)

// Resolve one admin mapping per search. Do not follow chains or cycles.
func titleCandidates(title string, lookup aliasLookup) ([]string, error) {
	managed, err := resolveTitleAlias(title, lookup)
	if err != nil {
		return nil, err
	}
	var candidates []string
	if managed != "" && managed != title {
		candidates = append(candidates, managed)
	}
	candidates = append(candidates, title)
	for _, alt := range alternateTitles(title) {
		if alt != managed && alt != title {
			candidates = append(candidates, alt)
		}
	}
	return candidates, nil
}

func searchTitleVariants[Results ~[]Item, Item any](title string, search func(string) (Results, error), lookup aliasLookup) (Results, error) {
	candidates, err := titleCandidates(title, lookup)
	if err != nil {
		return nil, err
	}
	for _, candidate := range candidates {
		results, err := search(candidate)
		if err != nil || len(results) > 0 {
			return results, err
		}
	}
	return nil, nil
}

// Keep both sections on the same title, including premium-only matches.
type titlePages struct {
	title            string
	regular, premium []autofilter.Files
	premiumErr       error
}

func searchMovieTitles(title string, lookup aliasLookup, regular, premium func(string) ([]autofilter.Files, error)) (titlePages, error) {
	candidates, err := titleCandidates(title, lookup)
	if err != nil {
		return titlePages{}, err
	}
	for _, candidate := range candidates {
		// Both lookups use the same resolved title and deadline. Finish both
		// before advancing to another alias or changing the query.
		var muxed []autofilter.Files
		var premiumErr error
		done := make(chan struct{})
		go func(title string) {
			defer close(done)
			defer func() {
				if recover() != nil {
					premiumErr = errors.New("premium search worker failed")
				}
			}()
			muxed, premiumErr = premium(title)
		}(candidate)
		files, err := regular(candidate)
		<-done
		if err != nil {
			return titlePages{}, err
		}
		if len(files) > 0 || len(muxed) > 0 || premiumErr != nil {
			return titlePages{title: candidate, regular: files, premium: muxed, premiumErr: premiumErr}, nil
		}
	}
	return titlePages{title: title}, nil
}

var numberWords = map[string]string{
	"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
	"six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
	"eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15",
	"sixteen": "16", "seventeen": "17", "eighteen": "18", "nineteen": "19", "twenty": "20",
	"hundred": "100", "thousand": "1000",
}

func alternateTitles(title string) []string {
	title, seasonSuffix, _ := functions.SplitSeasonQuery(strings.ToLower(title))
	words := strings.Fields(title)
	if len(words) < 2 {
		return nil
	}
	original := strings.Join(words, " ")
	var candidates []string
	add := func(candidate string) {
		if candidate != original {
			if seasonSuffix != "" {
				candidate += " " + seasonSuffix
			}
			for _, existing := range candidates {
				if candidate == existing {
					return
				}
			}
			candidates = append(candidates, candidate)
		}
	}

	// The 100 has an established spoken name. Keep any episode suffix intact.
	if words[0] == "the" {
		switch words[1] {
		case "hundred":
			add(strings.Join(append([]string{"the", "100"}, words[2:]...), " "))
		case "100":
			add(strings.Join(append([]string{"the", "hundred"}, words[2:]...), " "))
		}
	}

	numeric := make([]string, 0, len(words))
	for i := 0; i < len(words); i++ {
		word := words[i]
		if word == "one" && i+1 < len(words) && (words[i+1] == "hundred" || words[i+1] == "thousand") {
			i++
			word = words[i]
		}
		if number, ok := numberWords[word]; ok {
			word = number
		}
		numeric = append(numeric, word)
	}
	add(strings.Join(numeric, " "))
	words = strings.Fields(original)
	for i, number := range words {
		for word, digits := range numberWords {
			if number == digits {
				words[i] = word
				break
			}
		}
	}
	add(strings.Join(words, " "))
	return candidates
}
