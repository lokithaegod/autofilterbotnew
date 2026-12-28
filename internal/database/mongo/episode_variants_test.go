package mongo

import (
	"regexp"
	"testing"
)

func TestMentalistSearchVariants(t *testing.T) {
	tags := []string{"S.01E10", "S01.E10", "S.01.E.10", "S01 E10", "Season 01 Episode 10", "1x10", "S01E10"}
	for _, query := range append(tags, "S01", "Season 1") {
		re := regexp.MustCompile(filenameSearchPattern("the mentalist " + query))
		for _, tag := range tags {
			for _, name := range []string{"The.Mentalist." + tag + ".mkv", tag + ".The.Mentalist.720p.mkv"} {
				if !re.MatchString(name) {
					t.Errorf("%s missed %s", query, name)
				}
			}
		}
		if re.MatchString("The.Mentalist.S02E10.mkv") || re.MatchString("The.Mentalist.S10E10.mkv") {
			t.Fatal(query)
		}
		if query != "S01" && query != "Season 1" && (re.MatchString("The.Mentalist.S01E100.mkv") || re.MatchString("The.Mentalist.1x11.mkv")) {
			t.Fatal(query)
		}
	}
}
