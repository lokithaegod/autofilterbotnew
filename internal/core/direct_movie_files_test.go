package core

import (
 "strings"
 "testing"

 "github.com/Jisin0/autofilterbot/internal/autofilter"
 "github.com/Jisin0/autofilterbot/internal/config"
 "github.com/Jisin0/autofilterbot/internal/model"
)

func testDirectFile(id,name string)autofilter.File{
 return autofilter.File{File:model.File{UniqueId:id,FileName:name,FileSize:1400000000}}
}

func TestDirectFilesUseRegularSectionWithSubtitleDocumentsLast(t *testing.T){
 pages:=[]autofilter.Files{{
  testDirectFile("en1","Cast.Away.2000.720p.English.Sub.mkv"),
  testDirectFile("ml2","Cast.Away.2000.1080p.BluRay.mkv"),
  testDirectFile("other1","Cast.Away.2000.480p.mkv"),
  testDirectFile("srt","Cast.Away.2000.English.srt"),
  testDirectFile("ml1","Cast.Away.2000.720p.BluRay.mp4"),
  testDirectFile("mlsrt","Cast.Away.2000.720p.srt"),
  testDirectFile("unknown","Cast.Away.2000.1080p.mkv"),
  testDirectFile("malzip","Cast.Away.2000.മലയാളം.zip"),
 }}
 groups:=groupDirectMovieFiles(pages,nil)
 regular:=groups.regular()
 if len(regular)!=8 || regular[0].UniqueId!="other1" || regular[5].UniqueId!="mlsrt" {
  t.Fatalf("expected all regular results with videos before subtitle files: %+v",regular)
 }
 keyboard:=directFileKeyboard("abcdefghijklmno",groups,"ml",0,1,"AutofilterMGbot",&config.Config{})
 if !strings.Contains(keyboard[0][0].Text,"Regular Files 👇 (8)") {t.Fatalf("unexpected header: %+v",keyboard)}
 for _,row:=range keyboard{for _,button:=range row{
  if strings.HasPrefix(button.CallbackData,"card|"){t.Fatal("movie card callback must not appear in direct view")}
  if len(button.CallbackData)>64{t.Fatalf("callback over Telegram limit: %q",button.CallbackData)}
 }}
}

func TestDirectEnglishRequiresPositiveEvidence(t *testing.T){
 examples:=[]struct{name string;english bool}{
  {"Film.2018.ENG.1080p.BluRay.mkv",false},
  {"Film.2018.English.Audio.mkv",false},
  {"Film.2018.720p.English.Sub.mp4",true},
  {"Film.2018.1080p.Eng.Subs.mkv",true},
  {"Film.2018.English.srt",true},
  {"Film.2018.Eng.srt",true},
  {"Film.2018.Tamil.srt",false},
  {"Film.2018.BluRay.മലയാളം.srt",false},
  {"Film.2018.English.zip",true},
 }
 for _,tc:=range examples{if got:=isEnglishMarked(tc.name);got!=tc.english{t.Errorf("%q English=%v want %v",tc.name,got,tc.english)}}
}

func TestDirectNoMalayalamOrEmptyCategories(t *testing.T){
 groups:=groupDirectMovieFiles([]autofilter.Files{{testDirectFile("one","Movie.2020.1080p.mkv")}},nil)
 if groups.firstKind()!="en"{t.Fatalf("expected regular files when no tags, got %q",groups.firstKind())}
 keyboard:=directFileKeyboard("abcdefghijklmno",groups,groups.firstKind(),0,1,"AutofilterMGbot",&config.Config{})
 for _,row:=range keyboard{for _,button:=range row{
  if strings.Contains(button.Text,"Malayalam Sub & Files")||strings.Contains(button.Text,"Tamil Dubbed Files")||strings.Contains(button.Text,"Unverified"){
   t.Fatalf("empty or removed section should be hidden: %+v",keyboard)
  }
 }}
}

func TestDirectPagingAndSubtitleLastAcrossPages(t *testing.T){
 files:=make(autofilter.Files,0)
 for i:=0;i<9;i++{
  id:=string(rune('a'+i))
  files=append(files,testDirectFile(id,"Film.2020.720p.mkv"))
 }
 files=append(files,testDirectFile("subtitle","Film.2020.മലയാളം.srt"))
 groups:=groupDirectMovieFiles([]autofilter.Files{files},nil)
 if got:=len(groups.regular());got!=10{t.Fatalf("expected ten, got %d",got)}
 key:=directFileKeyboard("abcdefghijklmno",groups,"ml",0,1,"AutofilterMGbot",&config.Config{})
 next:=false
 for _,row:=range key{for _,button:=range row{if button.CallbackData=="direct|abcdefghijklmno_en_1"{next=true}}}
 if !next{t.Fatal("next page missing")}
 second:=directFileKeyboard("abcdefghijklmno",groups,"ml",1,1,"AutofilterMGbot",&config.Config{})
 foundSRT:=false
 for _,row:=range second{for _,button:=range row{if strings.Contains(button.Text,"മലയാളം.srt"){foundSRT=true}}}
 if !foundSRT{t.Fatal("Malayalam subtitle should be on final page after video files")}
}

func TestTamilDubbedGroupAndVisibleButtons(t *testing.T){
 files:=[]autofilter.Files{{
  testDirectFile("ml","Film.2020.720p.mkv"),
  testDirectFile("ta1","Film.2020.720p.Tamil.Dubbed.mkv"),
  testDirectFile("ta2","Film.2020.1080p.Tam.Dub.mp4"),
  testDirectFile("srt","Film.2020.Tamil.srt"),
  testDirectFile("other","Film.2020.1080p.BluRay.mkv"),
 }}
 groups:=groupDirectMovieFiles(files,nil)
 if len(groups.TamilVideos)!=2{t.Fatalf("expected 2 Tamil dubbed, got %d",len(groups.TamilVideos))}
 if groups.TamilVideos[0].UniqueId!="ta1"||groups.TamilVideos[1].UniqueId!="ta2"{t.Fatalf("Tamil dubbed files not quality-sorted: %+v",groups.TamilVideos)}
 if len(groups.regular())!=3{t.Fatalf("expected three regular files: %+v",groups.regular())}
 keyboard:=directFileKeyboard("abcdefghijklmno",groups,"en",0,1,"AutoFilterMGbot",&config.Config{})
 hasTamil:=false
 for _,row:=range keyboard{for _,btn:=range row{
  if strings.Contains(btn.Text,"Tamil Dubbed Files 👇 (2)"){hasTamil=btn.Style=="success"}
 }}
 if !hasTamil{t.Errorf("missing styled Tamil section: %+v",keyboard)}
 for kind,style:=range map[string]string{"ta":"success","en":"primary"} {
  open:=directFileKeyboard("abcdefghijklmno",groups,kind,0,1,"AutoFilterMGbot",&config.Config{})
  if open[0][0].Style!=style || open[0][0].CallbackData!="ignore" {
   t.Errorf("active section %s has unexpected button: %+v",kind,open[0][0])
  }
 }
}
func TestTamilDubbedFilenameTags(t *testing.T){
 for _,name:=range []string{"Film.2020.Tamil.srt","Film.2020.Subs_Tamil.mkv","Film.2020.Tamil_Sub.mkv","Film.2020.Tamara.mkv","Film.2020.Tamil.Sub.mkv","Film.2020.Tamil.Subtitles.zip"}{
  if isTamilDubbedVideo(name){t.Errorf("false Tamil dubbed classification: %s",name)}
 }
 for _,name:=range []string{"Film.2020.Tamil.Dubbed.mkv","Film.2020.Tam.Dub.mp4","Film.2020.Tamil-Dub-720p.mkv","Film.2020.Tamil.Audio.mkv","Film.2020.Tamil.mkv","Film.2020.Tamil.Dubb.mkv","Film.2020.Dubbed.mkv","Film.2020.[Tam + Te.mkv"}{
  if !isTamilDubbedVideo(name){t.Errorf("missed explicit Tamil dub: %s",name)}
 }
}

func TestCaptionTaggedTamilMovieGoesToTamilSection(t *testing.T){
 pages:=[]autofilter.Files{{
  testDirectFile("ta","Film.2020.720p.BluRay.mkv"),
  testDirectFile("ml","Film.2020.1080p.BluRay.mkv"),
  testDirectFile("both","Film.2020.480p.BluRay.mkv"),
  testDirectFile("srt","Film.2020.Malayalam.srt"),
  testDirectFile("en","Film.2020.720p.ENG.BluRay.mkv"),
  testDirectFile("tafilename","Film.2020.1080p.Tamil.Dubbed.mkv"),
 }}
 groups:=groupDirectMovieFiles(pages,map[string]bool{"ta":true,"both":true})
 if len(groups.TamilVideos)!=3 || groups.TamilVideos[0].UniqueId!="both" ||
  groups.TamilVideos[1].UniqueId!="ta" || groups.TamilVideos[2].UniqueId!="tafilename" {
  t.Fatalf("caption-marked Tamil and filename-marked Tamil should group together: %+v",groups.TamilVideos)
 }
 if len(groups.regular())!=3 {
  t.Fatalf("remaining files should stay available in regular results: %+v",groups.regular())
 }
}
