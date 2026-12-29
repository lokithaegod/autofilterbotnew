package core

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

const dramaExample = "@Cine_budd_y.DramaOST.S01E06.D.P.2021.720p.NF.WEB-DL.x265.mkv"

func TestDramaRelease(t *testing.T) {
	for _, name := range []string{dramaExample, functions.RemoveSymbols(functions.RemoveExtension(dramaExample)), "DramaOST.S01E06.DP.2021.720p", "Cine budd y dramaost S01E06 D P 2021"} {
		file := testDirectFile("dp", name)
		pages := []autofilter.Files{{file}}
		if len(matchingSeasonFiles(pages, "all", "all", "1")) != 1 || len(matchingSeasonFiles(pages, "all", "all", "2")) != 0 {
			t.Fatal(name)
		}
		title, s, e, ok := autofilter.EpisodeInfo(name)
		if !ok || title != "dp 2021" || s != 1 || e != 6 {
			t.Fatal(name, title, s, e)
		}
		if got := file.PremiumButtonText(); !strings.HasPrefix(got, "S01E06 · ") || !strings.Contains(got, " · DP (2021)") || strings.Contains(got, "DramaOST") {
			t.Fatal(got)
		}
		if candidate, ok := titleCandidate(name); !ok || candidate.Normal != "dp 2021" {
			t.Fatal(name, candidate)
		}
		if file.FileName != name {
			t.Fatal("mutated source name")
		}
	}
	if title, _, _, _ := autofilter.EpisodeInfo("DramaOST.S02E03.Other.Show.2024.1080p"); title != "other show 2024" {
		t.Fatal(title)
	}
	if title, _, _, _ := autofilter.EpisodeInfo("Real.Show.S01E06.D.P.2021.mkv"); title != "real show" {
		t.Fatal(title)
	}
}

func TestDramaSearchMongo(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated local mongod on 27189")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", zap.NewNop(), mongo.NewClientOpts{DatabaseName: "test_drama_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	prev := _app
	_app = &Core{App: app.App{DB: db, Log: zap.NewNop()}, Ctx: ctx}
	defer func() { _app = prev }()
	for _, name := range []string{dramaExample, strings.Replace(dramaExample, "E06", "E05", 1), "Other.Show.S01E06.D.P.2021.mkv", "Show.S01E06.DPX.2021.mkv"} {
		f := &model.File{UniqueId: name, FileId: name, FileName: functions.RemoveSymbols(functions.RemoveExtension(name)), OriginalFileName: name, FileType: "video", ChatId: model.PremiumChannelID}
		if err := db.SaveFile(f); err != nil {
			t.Fatal(err)
		}
	}
	for q, want := range map[string]int{"DP": 2, "D.P.": 2, "DP 2021": 2, "DP S01": 2, "DP 2021 Season 1": 2, "DP S01E06": 1, "DP S02": 0, "DP S01E04": 0, "DP 2022": 0, "DramaOST": 0} {
		r, err := indexedPages(ctx, parseMovieSearch(autofilter.Sanitize(q)))
		if err != nil {
			t.Fatal(q, err)
		}
		if searchCount(r.Files) != 0 || searchCount(r.PremiumFiles) != want {
			t.Errorf("%s got %d free %d premium, want %d premium", q, searchCount(r.Files), searchCount(r.PremiumFiles), want)
		}
		if want == 2 && searchCount(r.PremiumFiles) == 2 && !strings.Contains(r.PremiumFiles[0][0].FileName, "E05") {
			t.Fatal("wrong order")
		}
	}
}
