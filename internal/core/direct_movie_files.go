package core

import (
 "fmt"
 "regexp"
 "sort"
 "strings"

 "github.com/Jisin0/autofilterbot/internal/autofilter"
 "github.com/Jisin0/autofilterbot/internal/captiontags"
 "github.com/PaulSonOfLars/gotgbot/v2"
 "github.com/PaulSonOfLars/gotgbot/v2/ext"
 "go.uber.org/zap"
)

const directPageSize=7

var englishSubMarker=regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:english[ ._-]*(?:subs?|subtitles?)|eng[ ._-]*(?:subs?|subtitles?)|(?:subs?|subtitles?)[ ._-]*english)(?:[^a-z0-9]|$)`)
var englishSRTMarker=regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:english|eng)(?:[^a-z0-9]|$)`)
// Release labels are filename hints. Strip explicit Tamil subtitle labels
// before matching standalone audio and dub tags.
var tamilDubMarker=regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:(?:tamil|tam)(?:[ ._-]*(?:dub|dubb|dubbed))?|dubbed)(?:[^a-z0-9]|$)`)
var tamilSubtitleMarker=regexp.MustCompile(`(?i)\b(?:(?:tamil|tam)[ ._-]*(?:subs?|subtitles?)|(?:subs?|subtitles?)[ ._:-]*(?:tamil|tam))\b`)

func isTamilDubbedVideo(name string)bool{
 if isMovieSubtitleDocument(name){return false}
 // Underscores are filename separators, including for subtitle tags.
 name=strings.ReplaceAll(name,"_"," ")
 name=tamilSubtitleMarker.ReplaceAllString(name," ")
 return tamilDubMarker.MatchString(name)||strings.Contains(name,"தமிழ் டப்")
}

var qualityMarker=regexp.MustCompile(`(?i)(?:^|[^0-9])(2160|1080|720|480|360)p(?:[^a-z0-9]|$)`)

type directMovieGroups struct {
 RegularVideos autofilter.Files
 RegularSubs autofilter.Files
 TamilVideos autofilter.Files
 Episodes autofilter.Files
}

func isMovieSubtitleDocument(name string)bool{
 return isSubtitleFile(name)||strings.HasSuffix(strings.ToLower(strings.TrimSpace(name)),".zip")
}

func isEnglishMarked(name string)bool{
 if englishSubMarker.MatchString(name){return true}
 if isMovieSubtitleDocument(name) && englishSRTMarker.MatchString(name) {return true}
 return false
}

func fileQuality(name string)int{
 m:=qualityMarker.FindStringSubmatch(name)
 if len(m)<2{return 9999}
 switch m[1]{
 case "360":return 360
 case "480":return 480
 case "720":return 720
 case "1080":return 1080
 case "2160":return 2160
 }
 return 9999
}

func sortDirectVideos(files autofilter.Files){
 sort.SliceStable(files,func(i,j int)bool{
  if files[i].FileSize != files[j].FileSize {return files[i].FileSize < files[j].FileSize}
  a,b:=fileQuality(files[i].FileName),fileQuality(files[j].FileName)
  if a!=b{return a<b}
  return strings.ToLower(files[i].FileName)<strings.ToLower(files[j].FileName)
 })
}

func sortDirectSubs(files autofilter.Files){
 sort.SliceStable(files,func(i,j int)bool{
  if files[i].FileSize != files[j].FileSize {return files[i].FileSize < files[j].FileSize}
  return strings.ToLower(files[i].FileName)<strings.ToLower(files[j].FileName)
 })
}

func groupDirectMovieFiles(pages []autofilter.Files,tamilTagged map[string]bool)directMovieGroups {
 var g directMovieGroups
 for _,page:=range pages{for _,f:=range page{
  name:=sourceFileName(f.File)
  if autofilter.IsEpisode(name) {
   g.Episodes=append(g.Episodes,f)
   continue
  }
  subtitle:=isMovieSubtitleDocument(name)
  tamil:=tamilTagged[f.UniqueId]
  if f.Caption!=nil {
   tamil=captiontags.IsTamilDubbedCaption(*f.Caption)
  }
  video := captiontags.IsVideoUpload(name, f.FileType == "video")
  legacyTamilVideo := f.OriginalFileName == "" && !subtitle && tamil
  switch{
  case (video && (tamil || isTamilDubbedVideo(name))) || legacyTamilVideo:
   g.TamilVideos=append(g.TamilVideos,f)
  default:
   if subtitle{g.RegularSubs=append(g.RegularSubs,f)}else{g.RegularVideos=append(g.RegularVideos,f)}
  }
 }}
 sortDirectVideos(g.RegularVideos)
 sortDirectSubs(g.RegularSubs)
 sortDirectVideos(g.TamilVideos)
 return g
}

func (g directMovieGroups)regular()autofilter.Files{
 files:=make(autofilter.Files,0,len(g.RegularVideos)+len(g.RegularSubs))
 files=append(files,g.RegularVideos...)
 return append(files,g.RegularSubs...)
}
func (g directMovieGroups)selected(kind string)autofilter.Files{
 switch kind{
 case "en":return g.regular()
 case "ta":return g.TamilVideos
 case "tv":return g.Episodes
 case "other":return g.regular() // Backward-compatible with previously sent buttons.
 }
 return nil
}
func (g directMovieGroups)firstKind()string{
 if len(g.RegularVideos)+len(g.RegularSubs)>0{return "en"}
 if len(g.TamilVideos)>0{return "ta"}
 return "en"
}

func directFileCallback(id,kind string,page int)string{
 return fmt.Sprintf("direct|%s_%s_%d",id,kind,page)
}

func directFileKeyboard(id string,g directMovieGroups,kind string,page int,chatID int64,username string,opts autofilter.ProcessFilesOptions,originalLanguage ...string)[][]gotgbot.InlineKeyboardButton{
 if kind!="ml"&&kind!="en"&&kind!="ta"&&kind!="tv"&&kind!="other"{kind=g.firstKind()}
 if kind=="other"||kind=="ml"{kind="en"} // Older callback compatibility
 selected:=g.selected(kind)
 if len(selected)==0{kind=g.firstKind();selected=g.selected(kind)}
 maxPages:=(len(selected)+directPageSize-1)/directPageSize
 if maxPages<1{maxPages=1}
 if page<0{page=0}
 if page>=maxPages{page=maxPages-1}
 result:=make([][]gotgbot.InlineKeyboardButton,0,14)
 result=append(result,[]gotgbot.InlineKeyboardButton{movieSectionButton(kind,len(selected),"ignore")})
 start:=page*directPageSize
 end:=start+directPageSize
 if end>len(selected){end=len(selected)}
 if start<end{
  // Use the same file-delivery links as the existing bot.
  var franchise []directFranchiseEntry
  if kind!="tv" {franchise=organizeDirectFranchise(selected)}
  var numbered numberedFranchise
  if kind!="tv" && franchise==nil && len(originalLanguage)>1 {
   numbered=findNumberedFranchise(originalLanguage[1],g.regular(),g.TamilVideos)
   franchise=numbered.entries(selected)
  }
  if franchise!=nil {
   previous:=0
   for _,entry:=range franchise[start:end] {
    if entry.part!=previous {
     label:="Other matching files"
     switch {
     case numbered.title!="" && entry.part<100: label=fmt.Sprintf("🎬 %s %d",numbered.title,entry.part)
     case numbered.title!="":
     case entry.part<=8: label=fmt.Sprintf("🎬 Harry Potter %d",entry.part)
     case entry.part==9: label="Harry Potter extras & unclassified files"
     }
     result=append(result,[]gotgbot.InlineKeyboardButton{{Text:label,CallbackData:"ignore"}})
     previous=entry.part
    }
    result=append(result,autofilter.Files{entry.file}.Process(chatID,username,opts)...)
   }
  } else {
   result=append(result,selected[start:end].Process(chatID,username,opts)...)
  }
 }else{
  result=append(result,[]gotgbot.InlineKeyboardButton{{Text:"No files in this section",CallbackData:"ignore"}})
 }
 if maxPages>1{
  nav:=make([]gotgbot.InlineKeyboardButton,0,3)
  if page>0{nav=append(nav,gotgbot.InlineKeyboardButton{Text:"⬅️",CallbackData:directFileCallback(id,kind,page-1)})}
  nav=append(nav,gotgbot.InlineKeyboardButton{Text:fmt.Sprintf("Page %d/%d",page+1,maxPages),CallbackData:"ignore"})
  if page+1<maxPages{nav=append(nav,gotgbot.InlineKeyboardButton{Text:"➡️",CallbackData:directFileCallback(id,kind,page+1)})}
  result=append(result,nav)
 }
 if n:=len(g.RegularVideos)+len(g.RegularSubs);n>0&&kind!="en"{
  result=append(result,[]gotgbot.InlineKeyboardButton{movieSectionButton("en",n,directFileCallback(id,"en",0))})
 }
 if len(g.TamilVideos)>0&&kind!="ta"{
  result=append(result,[]gotgbot.InlineKeyboardButton{movieSectionButton("ta",len(g.TamilVideos),directFileCallback(id,"ta",0))})
 }
 if len(g.Episodes)>0&&kind!="tv"{
  result=append(result,[]gotgbot.InlineKeyboardButton{movieSectionButton("tv",len(g.Episodes),directFileCallback(id,"tv",0))})
 }
 result=append(result,filterButtons(id)...)
 if len(originalLanguage)>0 {
  if row:=originalLanguageRow(id,originalLanguage[0]);len(row)>0 {result=append(result,row)}
 }
 result=append(result,downloadHelpButton())
 result=append(result,[]gotgbot.InlineKeyboardButton{{Text:"📁 Original file filters",CallbackData:fmt.Sprintf("navg|%s_0",id)}})
 return result
}

func movieSectionButton(kind string,count int,callback string) gotgbot.InlineKeyboardButton {
 label,style:="📁 Regular Files 👇","primary"
 switch kind {
 case "ta":
  label,style="🎙️ Tamil Dubbed Files 👇","success"
 case "tv":
  label,style="📺 TV Episodes","primary"
 }
 return gotgbot.InlineKeyboardButton{Text:fmt.Sprintf("%s (%d)",label,count),Style:style,CallbackData:callback}
}

func directMovieGroupsFromDB(pages []autofilter.Files)(directMovieGroups,error){
 ids:=make([]string,0)
 for _,p:=range pages{for _,f:=range p{ids=append(ids,f.UniqueId)}}
 tamilTags,err:=_app.DB.FindTamilDubCaptionTags(ids)
 if err!=nil{return directMovieGroups{},err}
 return groupDirectMovieFiles(pages,tamilTags),nil
}

// DirectFileCallback navigates a single result's inline language sections.
// Only the original search requester may change the view.
func DirectFileCallback(bot *gotgbot.Bot,ctx *ext.Context)error{
 c:=ctx.CallbackQuery
 if c==nil{return nil}
 parts:=strings.Split(c.Data,"|")
 if len(parts)!=2{return nil}
 args:=strings.Split(parts[1],"_")
 if len(args)!=3{return nil}
 id,kind:=args[0],args[1]
 var page int
 if _,err:=fmt.Sscanf(args[2],"%d",&page);err!=nil||page<0{return nil}
 session,ok,err:=_app.Cache.Autofilter.Get(id)
 if err!=nil||!ok{_,_=c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Search expired. Search again.",ShowAlert:true});return nil}
 if session.FromUser!=c.From.Id{_,_=c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Only the requester can use these buttons.",ShowAlert:true});return nil}
 blocked,err:=_app.DB.IsUserBlocked(c.From.Id)
 if err!=nil||blocked{_,_=c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Search temporarily unavailable.",ShowAlert:true});return nil}
 if kind!="ml"&&kind!="en"&&kind!="ta"&&kind!="tv"&&kind!="other"{_,_=c.Answer(bot,nil);return nil}
 if kind=="other"||kind=="ml"{kind="en"} // Old button messages keep working
 if hasEpisodes(session.Files)&&!hasMixedMovieFranchise(session.FranchiseTitle,session.Files){_,_=c.Answer(bot,nil);return nil}
 groups,err:=directMovieGroupsFromDB(session.Files)
 if err!=nil{
  _app.Log.Warn("direct files: tag lookup unavailable",zap.Error(err))
  _,_=c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Audio labels unavailable. Please retry.",ShowAlert:true})
  return nil
 }
 keyboard:=directFileKeyboard(id,groups,kind,page,c.Message.GetChat().Id,bot.Username,_app.Config,session.OriginalLanguage,session.FranchiseTitle)
 _,_,err=c.Message.EditReplyMarkup(bot,&gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup:gotgbot.InlineKeyboardMarkup{InlineKeyboard:keyboard}})
 if err!=nil{_app.Log.Warn("direct files: edit markup failed",zap.Error(err))}
 _,_=c.Answer(bot,nil)
 return nil
}
