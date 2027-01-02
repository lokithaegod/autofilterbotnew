package core

import (
	"fmt"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/amarnathcjd/gogram/telegram"
	"strings"
	"testing"
	"time"
	"unicode/utf16"
)

func TestGroupMissSource(t *testing.T) {
	m := &gotgbot.Message{Chat: gotgbot.Chat{Type: "supergroup", Id: -123}, From: &gotgbot.User{Id: 4}}
	now := time.Now()
	var groups linkedDiscussions
	groups.replace([2]int64{-123, -456}, now)
	for _, id := range []int64{-123, -456, -789, 0} {
		m.Chat.Id = id
		if groups.accepts(m, now) != (id == -123 || id == -456) {
			t.Fatal(id)
		}
	}
	m.Chat.Id = -123
	if groups.accepts(m, now.Add(time.Hour)) {
		t.Fatal("stale mapping")
	}
	m.Chat.Type = "private"
	if groups.accepts(m, now) {
		t.Fatal("private")
	}
	m.Chat.Type = "group"
	m.From.IsBot = true
	if groups.accepts(m, now) {
		t.Fatal("bot")
	}
}
func TestImportMovieIdentity(t *testing.T) {
	for _, tc := range []struct {
		name string
		ok   bool
	}{
		{"[CC].The.Chaser.2008.Korean.720p.mkv", true},
		{"The.Chaser.2008.Korean.srt", false},
		{"The.Chaser.2008.Korean.S01E02.mkv", false},
		{"The.Chaser.2009.Korean.mkv", false},
		{"The.Chaser.2008.Tamil.mp4", false},
		{"The.Chaser.2.2008.Korean.mkv", false},
		{"The.Chaser.Korean.mp4", true},
	} {
		if matchesImport(tc.name, "the chaser", "2008", "kor") != tc.ok {
			t.Error(tc)
		}
	}
	if importQuery("the chaser", "2008", "kor") != "the chaser 2008 Korean" {
		t.Error("query")
	}
	for _, v := range []string{"https://t.me/test", "/start", "hello", "test@example.com", "1234567890", "a\nb"} {
		if importQuery(v, "", "") != "" {
			t.Error(v)
		}
	}
}

func resultList(labels ...string) *telegram.ReplyInlineMarkup {
	k := &telegram.ReplyInlineMarkup{}
	for i, s := range labels {
		k.Rows = append(k.Rows, &telegram.KeyboardButtonRow{Buttons: []telegram.KeyboardButton{&telegram.KeyboardButtonCallback{Text: s, Data: []byte{byte(i)}}}})
	}
	return k
}
func TestProviderTVResults(t *testing.T) {
	p := newImportPlan("koffee with karan", "2004", "")
	p.index("Koffee.With.Karan.2004.S04E17.mp4", 100)
	if p.providers()[0] != tvProvider {
		t.Fatal(p)
	}
	kb := resultList("[1.27 GB] S03E19 Koffee With Karan 2004 Zoya", "[1.29 GB] S04E17 Koffee With Karan 2004 Zoya", "[1.53 GB] S05E17 Koffee With Karan 2004 Director", "[104 MB] Bepannah | Episode 168", "NEXT [1/7] ➡️")
	picks, next := p.buttons(kb, true, 1)
	if len(picks) != 2 || picks[0].key != "s5e17" || len(next) == 0 {
		t.Fatal(picks, next)
	}
	if p.fileKey("Koffee.With.Karan.2004.S03E19.Zoya.mp4", 101, true) != "s3e19" {
		t.Fatal("episode")
	}
	if p.fileKey("Koffee.With.Karan.2025.S03E19.mp4", 101, true) != "" {
		t.Fatal("wrong year")
	}
	p = newImportPlan("the mentalist s01e10", "", "")
	if p.fileKey("The.Mentalist.S.01E10.720p.mkv", 101, true) == "" || p.fileKey("The.Mentalist.S01E09.mkv", 100, true) != "" {
		t.Fatal(p)
	}
	p = newImportPlan("bepannah", "", "")
	if p.fileKey("Bepannah Episode 168 HD.mp4", 101, true) != "s0e168" {
		t.Fatal("absolute episode")
	}
}
func TestProviderAdditionalVersions(t *testing.T) {
	p := newImportPlan("gangubai kathiawadi", "2022", "")
	for _, size := range []int64{110, 120, 130} {
		p.index("Gangubai.Kathiawadi.2022.Hindi.mkv", size)
	}
	kb := resultList("[1.50 GB] Gangubai Kathiawadi 2022 720p NF x265", "[410 MB] Gangubai Kathiawadi 2024 Hindi", "[15 MB] Other 2022", "Join", "NEXT [1/3] ➡️")
	picks, next := p.buttons(kb, false, 1)
	if len(picks) != 1 || len(next) != 1 || !p.movies {
		t.Fatal(picks, next, p)
	}
	for _, size := range []int64{110, 120, 130, 140} {
		k := p.fileKey("Gangubai.Kathiawadi.2022.Hindi.720P.NF.Web-DL.x264-Tinymkv.xyz.mkv", size, false)
		if k == "" || p.seen[k] != (size != 140) {
			t.Fatal(k)
		}
	}
	kb.Rows[0].Buttons[0].(*telegram.KeyboardButtonCallback).RequiresPassword = true
	if picks, _ := p.buttons(kb, false, 1); len(picks) != 0 {
		t.Fatal("unsafe callback")
	}
}

func TestStoreCaption(t *testing.T) {
	name := "Gangubai.Kathiawadi.2022.NF.720p.x265.mkv"
	o := storeMediaOptions(name, name+"\n🎬 720p HEVC 10bit ⏳ 02:33:01\n🎧 Hindi, Tamil\n💬 ESUB\nAudio: EAC3 5.1 https://t.me/spam\nLatest Uploads: @ProSearchZ\nJoin Hindi channel\nBot Updates: t.me/foo\nDeleted in 5 minutes")
	want := name + "\n🎬 720p HEVC 10bit ⏳ 02:33:01\n🎧 Hindi, Tamil\n💬 ESUB\nAudio: EAC3 5.1"
	if !o.Silent || o.Caption != want || o.ParseMode != "plain" || o.Entities != nil {
		t.Fatalf("%q", o.Caption)
	}
	if storeMediaOptions(name, "").Caption != name {
		t.Fatal("missing filename")
	}
	long := storeMediaOptions(name, "Audio: "+strings.Repeat("🎧", 1200)).Caption.(string)
	if len(utf16.Encode([]rune(long))) > 1024 {
		t.Fatal("too long")
	}
}

func TestDottedStoreTitle(t *testing.T) {
	name := "How.To.Lose.A.Guy.In.10.Days.2003.720p.mkv"
	if got := storeMediaOptions(name, "Join @channel").Caption; got != name {
		t.Fatal(got)
	}
}

func TestStoreSameMB(t *testing.T) {
	p := newImportPlan("the chaser", "", "")
	const size = int64(750.42*100) * (1 << 20) / 100
	p.index("[CC].The.Chaser.2008.Korean.mkv", size)
	same := p.fileKey("The.Chaser.2008.720p.mp4", size+500, false)
	if same == "" || !p.seen[same] {
		t.Fatal("same displayed MB", same)
	}
	for _, k := range []string{p.fileKey("The.Chaser.2008.720p.mp4", size+12000, false), p.fileKey("The.Chaser.2026.720p.mp4", size, false)} {
		if k == "" || p.seen[k] {
			t.Fatal("distinct movie or size", k)
		}
	}
	if p.movieSizeIdentity("The.Chaser.2.720p.mkv", size) != "" {
		t.Fatal("sequel matched")
	}
	const large = int64(2 << 30)
	k := p.fileKey("The.Chaser.2008.1080p.mkv", large, false)
	p.seen[k] = true
	if !p.seen[p.fileKey("The.Chaser.2008.1080p.mp4", large+40, false)] || p.seen[p.fileKey("The.Chaser.2008.1080p.mkv", large+(1<<20), false)] {
		t.Fatal("GB precision")
	}
	p.index("The.Chaser.mkv", size*2)
	if !p.seen[p.fileKey("The.Chaser.2008.Hindi.mkv", size*2+10, false)] {
		t.Fatal("missing year")
	}
	tv := newImportPlan("the mentalist", "", "")
	tv.index("The.Mentalist.S01E01.mkv", size)
	if tv.seen[tv.fileKey("The.Mentalist.S01E02.mkv", size, true)] {
		t.Fatal("different episode")
	}
}

func TestMoviePages(t *testing.T) {
	p := newImportPlan("hello", "2007", "")
	var pages moviePages
	for i := 1; i <= 7; i++ {
		labels := []string{}
		for j := 0; j < 6; j++ {
			labels = append(labels, fmt.Sprintf("[%d MB] Hello Malayalam 720p", i*1000+100*j))
		}
		if i != 7 {
			labels = append(labels, "Next »")
		}
		kb := resultList(labels...)
		if !pages.accept(p, kb) {
			t.Fatal(i)
		}
		for j := 0; j < 6; j++ {
			if d := pages.action(); len(d) != 1 || d[0] != byte(j) {
				t.Fatal(i, j, d)
			}
		}
		if d := pages.action(); (d != nil) != (i != 7) {
			t.Fatal(i, d)
		}
		if pages.accept(p, kb) {
			t.Fatal("stale page")
		}
	}
	if pages.count != 7 {
		t.Fatal(pages.count)
	}
	for _, name := range []string{"Hello.mkv", "Hello.Malayalam.HDTVRip.720p.mkv", "Hello 2007 1080p.mkv"} {
		if p.fileKey(name, 1<<30, false) == "" {
			t.Fatal(name)
		}
	}
	for _, name := range []string{"Say Hello For Me 2007.mkv", "Hello Brother 720p.mkv", "Hello 2008.mkv", "Hello Malayalam 2011.mkv", "Hello S01E03.mkv", "Hello 2.mkv", "Hello.srt"} {
		if p.fileKey(name, 1<<30, false) != "" {
			t.Fatal(name)
		}
	}
	p.index("Hello.2007.1080p.mkv", 1000<<20)
	for _, mb := range []int64{900, 901, 1099, 1100} {
		if p.closeMovie("|test", mb<<20) != (mb > 900 && mb < 1100) {
			t.Fatal(mb)
		}
	}
}
