package autofilter

import (
 "testing"
 "github.com/Jisin0/autofilterbot/internal/model"
)

func TestEpisodeParsing(t *testing.T) {
 cases:=[]struct{name,title string;season,episode int;valid bool}{
  {"Ted.Lasso.S01E02.Biscuits.1080p.mkv","ted lasso",1,2,true},
  {"Ted.Lasso.S01E10.720p.mkv","ted lasso",1,10,true},
  {"The.100.S07E16.720p.mkv","the 100",7,16,true},
  {"Show.2x03.English.mp4","show",2,3,true},
  {"Some.Movie.2003.1080p.mkv","",0,0,false},
 }
 for _,tc:=range cases{
  got:=parseEpisode(tc.name)
  if got.valid!=tc.valid|| (tc.valid&&(got.title!=tc.title||got.season!=tc.season||got.episode!=tc.episode)){
   t.Errorf("parseEpisode(%q) = %#v",tc.name,got)
  }
 }
}
func TestEpisodeNaturalOrderAcrossPages(t *testing.T){
 makeFile:=func(name string) File{return File{File:model.File{FileName:name}}}
 pages:=[]Files{
  {makeFile("Ted.Lasso.S01E10.mkv"),makeFile("Ted.Lasso.S02E01.mkv")},
  {makeFile("Ted.Lasso.S01E02.mkv"),makeFile("Ted.Lasso.S01E01.mkv")},
 }
 SortEpisodes(pages)
 expected:=[]string{"Ted.Lasso.S01E01.mkv","Ted.Lasso.S01E02.mkv","Ted.Lasso.S01E10.mkv","Ted.Lasso.S02E01.mkv"}
 k:=0
 for _,page:=range pages{for _,file:=range page{
  if file.FileName!=expected[k]{t.Errorf("at %d got %q want %q",k,file.FileName,expected[k])}
  k++
 }}
}
func TestNonEpisodeOrderRemains(t *testing.T){
 pages:=[]Files{{{File:model.File{FileName:"Film B"}},{File:model.File{FileName:"Film A"}}}}
 SortEpisodes(pages)
 if pages[0][0].FileName!="Film B" {t.Fatal("non-episode results reordered")}
}

func TestEpisodeWithoutSeason(t *testing.T) {
	for _, name := range []string{"Signal.E09.HDTVRip.mkv", "Signal E2 720p"} {
		if !IsEpisode(name) {
			t.Errorf("%q should be recognized as an episode", name)
		}
		if season, ok := SeasonNumber(name); ok {
			t.Errorf("%q unexpectedly has season %d", name, season)
		}
	}
	for _, name := range []string{"E09.mkv", "Signal.E00.mkv", "Signal.HEVC.mkv"} {
		if IsEpisode(name) {
			t.Errorf("%q should not be recognized as an episode", name)
		}
	}
}

func TestSearchOrderingUsesSizeAfterEpisodeNumber(t *testing.T) {
 file := func(name string,size int64) File {
  return File{File:model.File{FileName:name, FileSize:size}}
 }
 pages := []Files{{file("Signal.S01E02.mkv", 10), file("Signal.S01E01.mkv", 200)},{file("Signal.S01E01.720p.mkv", 100)}}
 SortSearchResults(pages,"Signal")
 if pages[0][0].FileSize != 100 || pages[0][1].FileSize != 200 || pages[1][0].FileSize != 10 {
  t.Fatalf("expected episode then size order: %v", pages)
 }
 movies := []Files{{file("Movie.1080p.mkv", 200)}, {file("Movie.720p.mkv",100)}}
 SortSearchResults(movies,"Movie")
 if movies[0][0].FileSize != 100 || movies[1][0].FileSize != 200 {
  t.Fatalf("expected size order across movie pages: %v", movies)
 }
}
