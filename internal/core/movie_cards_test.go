package core

import (
 "strings"
 "testing"

 "github.com/Jisin0/autofilterbot/internal/autofilter"
 "github.com/Jisin0/autofilterbot/internal/model"
 "github.com/Jisin0/autofilterbot/internal/config"
)

func mockFile(name string)autofilter.File{return autofilter.File{File:model.File{FileName:name}}}

func TestMovieCardsGroupingSubtitlesAndYears(t *testing.T){
 pages:=[]autofilter.Files{
  {mockFile("Bruce.Almighty.2003.720p.BrRip.x264.YIFY.mp4"),
   mockFile("Bruce.Almighty.2003.1080p.BluRay.mkv"),
   mockFile("Bruce.Almighty.2003.BluRay.മലയാളം (1).srt")},
  {mockFile("Bruce.Almighty.2003.Tamil.srt"),mockFile("Bruce.Almighty.2010.720p.mkv"),
   mockFile("Prometheus.2012.720p.mkv")},
 }
 cards:=buildMovieCards(pages)
 if len(cards)!=3{t.Fatalf("expected 3 distinct movie year groups, got %d: %#v",len(cards),cards)}
 c:=cards[0]
 if c.Title!="Bruce Almighty"||c.Year!="2003"{t.Errorf("incorrect movie title: %q (%s)",c.Title,c.Year)}
 if len(c.Videos)!=2||len(c.Subs)!=2||c.MalayalamSubs!=1{t.Errorf("incorrect subtype groups: %+v",c)}
 if strings.Contains(cardLabel(c),"✅📜"){t.Errorf("filename-based subtitle badge must be disabled: %s",cardLabel(c))}
 if cards[1].Year!="2010"||cards[1].MalayalamSubs!=0{t.Errorf("subtitle badge leaked between years: %+v",cards[1])}
 if strings.Contains(cardLabel(cards[2]),"✅📜"){t.Errorf("other films must not inherit subtitle badge")}
}

func TestMovieCardsUnmatchedNamesAndEpisodes(t *testing.T){
 pages:=[]autofilter.Files{{mockFile("Mystery.Movie.720p.mkv"),mockFile("Mystery.Movie.1080p.mkv")}}
 if got:=len(buildMovieCards(pages));got!=2{t.Fatalf("unmatched filenames must not merge, got %d",got)}
 if hasEpisodes(pages){t.Fatal("movies incorrectly recognized as episodes")}
 episodes:=[]autofilter.Files{{mockFile("Ted.Lasso.S01E01.720p.mkv"),mockFile("Ted.Lasso.S01E02.1080p.mkv")}}
 if !hasEpisodes(episodes){t.Fatal("episodes not recognized")}
 if got:=len(buildMovieCards(episodes));got!=2{t.Fatalf("episodes must not be grouped as movies, got %d",got)}
}

func TestMovieCardKeyboardAndPages(t *testing.T){
 cards:=buildMovieCards([]autofilter.Files{{mockFile("Bruce.Almighty.2003.720p.mkv"),mockFile("Bruce.Almighty.2003.മലയാളം.srt")}})
 keyboard:=movieCardsKeyboard("abcdefghijklmno",cards,0)
 if len(keyboard)<3 {t.Fatalf("missing navigation or switch to file view: %+v",keyboard)}
 if strings.Contains(keyboard[1][0].Text,"✅📜"){t.Fatalf("caption-only cards must not show filename-based badge: %q",keyboard[1][0].Text)}
 if keyboard[0][0].CallbackData!="navg|abcdefghijklmno_0"{t.Fatal("original file list link changed")}
 if len(keyboard[1][0].CallbackData)>64{t.Fatal("callback data over Telegram's 64 byte limit")}
 detail:=movieDetailKeyboard("abcdefghijklmno",0,0,cards[0],123,"AutofilterMGbot","all",&config.Config{})
 if len(detail)<5 {t.Fatalf("caption-only cards must retain standard movie navigation: %+v",detail)}
 if !strings.HasSuffix(detail[1][0].Text,"Bruce Almighty (2003) · 720p") || detail[1][0].Url=="" {t.Fatalf("movie file missing: %+v",detail)}
}

func TestSameMovieWithDifferentSourceChannelLabels(t *testing.T) {
 pages:=[]autofilter.Files{
  {mockFile("Inception.2010.1080p.BluRay.mkv"),mockFile("@CC Links Inception.2010.720p.BRRip.mp4")},
  {mockFile("[CC].Inception.2010.720p.BluRay.mkv"),mockFile("Inception.2011.1080p.mkv")},
 }
 cards:=buildMovieCards(pages)
 if len(cards)!=2{t.Fatalf("expected a single 2010 card, plus separate 2011 movie: %+v",cards)}
 if cards[0].Title!="Inception"||cards[0].Year!="2010"{t.Fatalf("wrong canonical movie: %+v",cards[0])}
 if total:=len(cards[0].Videos)+len(cards[0].Other)+len(cards[0].Subs);total!=3{t.Fatalf("merged card should contain 3 releases, got %d",total)}
 if cards[1].Year!="2011"{t.Fatalf("different release year incorrectly merged: %+v",cards)}
 for _,name:=range []string{"@CC Links Inception.2010.1080p.mkv","[CC].Inception.2010.720p.mkv"}{
  title,year,key,ok:=titleFromFilename(name)
  if !ok||title!="Inception"||year!="2010"||key!="inception|2010"{t.Errorf("bad title cleanup for %s: %q, %q, %q, %v",name,title,year,key,ok)}
 }
}

func TestLegacyMovieCategoryButtonsOpenRegularFiles(t *testing.T) {
 cards:=buildMovieCards([]autofilter.Files{{mockFile("Inception.2010.1080p.mkv")}})
 for _,kind:=range []string{"all","tagged","other"} {
  menu:=movieDetailKeyboard("abcdefghijklmno",0,0,cards[0],123,"AutofilterMGbot",kind,&config.Config{})
  if !strings.HasSuffix(menu[1][0].Text,"Inception (2010) · 1080p") || menu[1][0].Url=="" {t.Fatalf("movie file missing for %s: %+v",kind,menu)}
 }
}

func TestCastAwayBrandedFilesGroupIntoOneCard(t *testing.T) {
 pages:=[]autofilter.Files{
  {mockFile("[CC].Cast.Away.2000.720p.BRRip.HEVC.mkv"),
   mockFile("[CC].Cast.Away.2000.1080p.BRRip.HEVC.mkv")},
  {mockFile("[CC].Cast.Away.2000.720p.BrRip.x264.YIFY.mp4"),
   mockFile("@moviezday.Cast.Away.2000.720p.BluRay.mp4")},
 }
 cards:=buildMovieCards(pages)
 if len(cards)!=1 {t.Fatalf("all Cast Away (2000) releases must form one card: %+v",cards)}
 card:=cards[0]
 if card.Title!="Cast Away" || card.Year!="2000" {t.Fatalf("incorrect film identity: %+v",card)}
 if files:=len(card.Videos)+len(card.Other)+len(card.Subs);files!=4 {
  t.Fatalf("expected four original movie files in merged card, got %d",files)
 }
 for _,name:=range []string{
  "@moviezday.Cast.Away.2000.720p.BluRay.mp4",
  "@moviezday Cast Away (2000) 1080p.mkv",
  "[CC].Cast.Away.2000.720p.BRRip.HEVC.mkv",
 } {
  title,year,key,ok:=titleFromFilename(name)
  if !ok||title!="Cast Away"||year!="2000"||key!="cast away|2000" {
   t.Errorf("filename %q incorrectly parsed: %q %q %q %v",name,title,year,key,ok)
  }
 }
}

func TestMovieCardKeepsRegularSubtitleDocuments(t *testing.T){
 pages:=[]autofilter.Files{{
  mockFile("[CC].A.Quiet.Place.2018.1080p.BRRip.mkv"),
  mockFile("A.Quiet.Place.2018.720p.BluRay.മലയാളം.zip"),
  mockFile("A.Quiet.Place.2018.English.zip"),
  mockFile("A.Quiet.Place.2018.മലയാളം.srt"),
 }}
 cards:=buildMovieCards(pages)
 if len(cards)!=1 {t.Fatalf("movie split into %d cards",len(cards))}
 if got:=len(cards[0].Subs);got!=2{t.Fatalf("expected Malayalam ZIP and SRT in subtitle group; got %d",got)}
 menu:=movieDetailKeyboard("abcdefghijklmno",0,0,cards[0],123,"AutofilterMGbot","all",&config.Config{})
 if len(menu)!=8 || menu[4][0].Url=="" {t.Errorf("expected links to all four files: %+v",menu)}
 if isMalayalamSubtitleArchive("A.Quiet.Place.2018.English.zip"){t.Fatal("English ZIP incorrectly classified as Malayalam")}
 if isMalayalamSubtitleArchive("Movie.2018.Malayalam.mkv"){t.Fatal("video extension incorrectly classified as archive")}
}

func TestCardLabelUsesOriginalHandleBoundaries(t *testing.T) {
 f:=mockFile("random channel Bad Genius 2024 1080p")
 f.OriginalFileName="@random_channel.Bad.Genius.2024.1080p.mkv"
 cards:=buildMovieCards([]autofilter.Files{{f}})
 if len(cards)!=1 || cardLabel(cards[0])!="🎬 Bad Genius (2024)" || cards[0].Title!="random channel Bad Genius" {t.Fatal(cards)}
}
