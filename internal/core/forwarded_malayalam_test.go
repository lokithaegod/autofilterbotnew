package core

import (
 "testing"

 "github.com/Jisin0/autofilterbot/internal/autofilter"
)

func TestForwardedSRTDisplaysInMalayalamSection(t *testing.T){
 cases:=[]struct{name string;tagged,want bool}{
  {"Cast.Away.2000.720p.srt",true,true},
  {"Cast.Away.2000.720p.srt",false,false},
  {"Cast.Away.2000.720p.മലയാളം.srt",false,true},
  {"A.Quiet.Place.2018.Malayalam.zip",false,true},
  {"A.Quiet.Place.2018.English.zip",false,false},
  {"Sweet_Home_2020_S01_COMPLETE_KOREAN_720p.zip",true,true},
  {"A.Quiet.Place.2018.1080p.mkv",true,true},
  {"A.Quiet.Place.2018.1080p.mkv",false,false},
 }
 for _,tc:=range cases{
  got:=isManuallySuitableMalayalamFile(tc.name,tc.tagged)
  if got!=tc.want{t.Errorf("%q tagged %v: got %v want %v",tc.name,tc.tagged,got,tc.want)}
 }
}

func TestAuthorizedCaptionChannel(t *testing.T){
 allowed:=[]int64{-1003931602584,-1001234567890}
 if !isAuthorizedCaptionChannel(-1003931602584,allowed){t.Fatal("known channel rejected")}
 if isAuthorizedCaptionChannel(-1009999999999,allowed){t.Fatal("unknown channel accepted")}
}

func TestForwardedZipStaysInSubtitleSectionForSanitizedIndexName(t *testing.T) {
 file:=testDirectFile("zip","Sweet Home 2020 S01 COMPLETE KOREAN 720p")
 file.OriginalFileName="Sweet_Home_2020_S01_COMPLETE_KOREAN_720p.zip"
 file.MalayalamSubTagged=true
 if got:=malayalamSubtitlePriority(file,false);got!=malayalamSubtitleFile {
  t.Fatalf("tagged archive classified as %d",got)
 }
 matches:=matchingSubtitleFiles([]autofilter.Files{{file}},"all","all","all","msub")
 if len(matches)!=1 || matches[0].UniqueId!="zip" {t.Fatalf("missing archive: %v",matches)}
}
