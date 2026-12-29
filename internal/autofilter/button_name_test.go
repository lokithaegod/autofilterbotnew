package autofilter

import (
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/shortener"
)

func TestButtonReleaseLabels(t *testing.T) {
	for raw, want := range map[string]string{
		"@I_M_D_B 12.Strong.2018.720p.BluRay.mkv":                                                    "12 Strong (2018) · 720p BluRay",
		"[CC].T-34.2018.Russian.480p.BluRay.x264-Pahe.mkv":                                           "T-34 (2018) · 480p BluRay x264",
		"GalaxyRG265 - Bad.Genius.2024.1080p.AMZN.WEBRip.DDP5.1.x265.10bit-GalaxyRG265.mkv":          "Bad Genius (2024) · 1080p WEBRip x265 10bit",
		"[TeamGoat] Thamma.2025.720p.10bit.DS4K.AMZN.WEBRip.HIN.AAC5.1.x265.HEVC.ESub-LSSJBroly.mkv": "Thamma (2025) · 720p 10bit WEBRip x265 HEVC",
		"@CC_The_Chaser_2008_720p_720p_BRRip-Pahe.in.mkv":                                            "The Chaser (2008) · 720p BRRip",
		"[MM] Galaxy.Quest.1999.1080p-MkvCage.mkv":                                                   "Galaxy Quest (1999) · 1080p",
		"ADCC Drama.2018.720p.mkv":                                                                   "Drama (2018) · 720p",
		"https://t.me/somechannel Mallu Movies - 1917.2019.1080p.mkv":                                "1917 (2019) · 1080p",
		"DramaOST.S01E06.D.P.2021.720p.NF.WEB-DL.x265.mkv":                                           "DP (2021) · 720p WEB-DL x265",
		"I M D B 12 Strong 2018 720p BluRay":                                                         "12 Strong (2018) · 720p BluRay",
		"Team Goat The Mentalist S01E10 720p":                                                        "The Mentalist · 720p",
		"[@other_channel] Film.2023.720p.mkv":                                                        "Film (2023) · 720p",
	} {
		f := File{File: model.File{FileName: functions.RemoveSymbols(raw), OriginalFileName: raw}}
		if got := f.buttonName(); got != want {
			t.Errorf("%q => %q want %q", raw, got, want)
		}
	}
}

type labelOpts bool

func (labelOpts) GetButtonTemplate() string         { return "📁 {file_size} · {file_name}" }
func (o labelOpts) GetSizeButton() bool             { return bool(o) }
func (labelOpts) GetShortener() shortener.Shortener { return shortener.Shortener{} }

func TestButtonActionsPreserved(t *testing.T) {
	caption := "@PIRO original"
	raw := "@movie_channel.The.Chaser.2008.720p.BluRay.mkv"
	file := model.File{UniqueId: "id", FileId: "telegram", FileName: "movie channel The Chaser 2008 720p BluRay", OriginalFileName: raw, Caption: &caption}
	fs := Files{{File: file, Audio: map[string]bool{"kor": true}}}
	row := fs.Process(123, "Bot", labelOpts(false))[0]
	split := fs.Process(123, "Bot", labelOpts(true))[0]
	selected := fs.SelectMenu("query", 2)[0][0]
	for _, text := range []string{row[0].Text, split[0].Text, fs[0].PremiumButtonText(), selected.Text} {
		if !strings.Contains(text, "Korean") || !strings.Contains(text, "The Chaser (2008) · 720p BluRay") || strings.Contains(text, "channel") {
			t.Fatal(text)
		}
	}
	want := "https://t.me/Bot?start=" + (URLData{FileUniqueId: "id", ChatId: 123}).Encode()
	if row[0].Url != want || split[1].Url != want || split[0].CallbackData != "fdetails|id" || selected.CallbackData != "sel|query_2_id" {
		t.Fatal("changed button action")
	}
	if fs[0].FileName != file.FileName || fs[0].OriginalFileName != raw || fs[0].FileId != "telegram" || *fs[0].Caption != "@PIRO original" {
		t.Fatal("modified file")
	}
}
