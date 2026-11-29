package core

import (
 "fmt"
 "regexp"
 "sort"
 "strconv"
 "strings"
 "unicode"

 "github.com/Jisin0/autofilterbot/internal/autofilter"
 "github.com/Jisin0/autofilterbot/internal/captiontags"
 "github.com/Jisin0/autofilterbot/pkg/callbackdata"
 "github.com/PaulSonOfLars/gotgbot/v2"
 "github.com/PaulSonOfLars/gotgbot/v2/ext"
 "go.uber.org/zap"
)

var qualityToken = regexp.MustCompile(`(?i)(^|[^a-z0-9])(480p|720p|1080p|2160p|4k)([^a-z0-9]|$)`)

func qualityMatches(name, quality string) bool {
 if quality == "all" { return true }
 found := qualityToken.FindStringSubmatch(strings.ToLower(name))
 if len(found) < 3 { return false }
 token := found[2]
 if token == "4k" { token = "2160p" }
 return token == quality
}

func languageMatches(name, language string) bool {
 if language == "all" { return true }
 if language == "mal" && strings.Contains(name,"മലയാളം") {return true}
 // Subtitle document labels are independent of the audio filter.
 for _, word := range strings.FieldsFunc(name,func(r rune)bool{return !unicode.IsLetter(r)&&!unicode.IsMark(r)}) {
  if captiontags.LanguageCode(word)==language{return true}
 }
 return false
}

// Subtitle files are independent Telegram documents, not video containers with
// subtitle tracks. Never promise an embedded subtitle based on an MKV filename.
var subtitleExtension = regexp.MustCompile(`(?i)\.(srt|ass|ssa|vtt|sub)$`)
var videoExtension = regexp.MustCompile(`(?i)\.(mkv|mp4|avi|mov|webm|m4v|ts)$`)
var malayalamSubtitleTag = regexp.MustCompile(`(?i)(^|[^a-z])(malayalam|malyalam|mal[._ -]*sub|m[._ -]*sub|msub)([^a-z]|$)`)
func isSubtitleFile(name string) bool { return subtitleExtension.MatchString(strings.TrimSpace(name)) }
func isMalayalamSubtitle(name string) bool {
 if !isSubtitleFile(name) {return false}
 return strings.Contains(name,"മലയാളം")||malayalamSubtitleTag.MatchString(name)
}
func subtitleMatches(name,kind string) bool {
 switch kind {
 case "all": return true
 case "video": return videoExtension.MatchString(strings.TrimSpace(name))
 case "sub": return isSubtitleFile(name)
 case "msub": return isMalayalamSubtitle(name)
 default: return false
 }
}
func matchingSubtitleFiles(pages []autofilter.Files,quality,language,season,kind string) autofilter.Files {
 var out autofilter.Files
 for _,page:=range pages {for _,f:=range page {
  name:=sourceFileName(f.File)
  if !qualityMatches(name,quality){continue}
  if kind=="msub" {
   if malayalamSubtitlePriority(f,false)==otherSubtitlePriority {continue}
  } else if !subtitleMatches(name,kind)&&(kind!="video"||f.FileType!="video"){continue}
  if language!="all" {
   audio:=f.Audio
   if audio==nil {audio=detectedAudio(f.File,false)}
   if kind=="sub"||(kind=="msub"&&isMovieSubtitleDocument(name)) {
    if !languageMatches(name,language)&&!(language=="mal"&&kind=="msub"){continue}
   } else if !audio[language] {continue}
  }
  if season!="all" {
   n,ok:=autofilter.SeasonNumber(f.FileName)
   if !ok||strconv.Itoa(n)!=season {continue}
  }
  out=append(out,f)
 }}
 return out
}

// Season selection runs after quality and language checks; "all" includes movies.
func matchingSeasonFiles(pages []autofilter.Files, quality, language, season string) autofilter.Files {
 return matchingSubtitleFiles(pages,quality,language,season,"all")
}

// Keep older API helper for existing test compatibility.
func matchingFiles(pages []autofilter.Files,quality,language string) autofilter.Files {
 return matchingSeasonFiles(pages,quality,language,"all")
}
func availableSeasons(pages []autofilter.Files) []int {
 seasons:=map[int]bool{}
 for _,page:=range pages {for _,f:=range page {
  if season,ok:=autofilter.SeasonNumber(f.FileName);ok {seasons[season]=true}
 }}
 var out []int
 for n:=range seasons {out=append(out,n)}
 sort.Ints(out)
 return out
}
const malayalamSubFilesLabel = "📜 Malayalam Sub Files 👇"
func originalLanguageLabel(code string) string {
 label:=captiontags.LanguageLabel(code)
 if label=="" {return ""}
 switch code {
 case "kor":label="🇰🇷 "+label
 case "eng":label="🇬🇧 "+label
 }
 return label+" Language Files 👇"
}

func originalLanguageRow(id,code string) []gotgbot.InlineKeyboardButton {
 label:=originalLanguageLabel(code)
 if label=="" {return nil}
 return []gotgbot.InlineKeyboardButton{{Text:label,Style:"primary",CallbackData:filterCallback(id,"all",code,"all","all",0)}}
}

// Keep the title-language shortcut at the end of the Malayalam results.
func searchFileRows(id,originalLanguage string, files autofilter.Files, lastPage bool, chatID int64, username string, opts autofilter.ProcessFilesOptions) [][]gotgbot.InlineKeyboardButton {
 shortcut:=originalLanguageRow(id,originalLanguage)
 if len(shortcut)==0 {return files.Process(chatID,username,opts)}
 split:=0
 for split<len(files) && malayalamSubtitlePriority(files[split],false)!=otherSubtitlePriority {split++}
 rows:=files[:split].Process(chatID,username,opts)
 if split<len(files) || lastPage {rows=append(rows,shortcut)}
 end:=split
 for end<len(files) && files[end].Audio[originalLanguage] {end++}
 rows=append(rows,files[split:end].Process(chatID,username,opts)...)
 if end<len(files) {
  rows=append(rows,[]gotgbot.InlineKeyboardButton{{Text:"Other files",CallbackData:"ignore"}})
 }
 return append(rows,files[end:].Process(chatID,username,opts)...)
}

func filterButtons(id string) [][]gotgbot.InlineKeyboardButton {
 return [][]gotgbot.InlineKeyboardButton{
  {{Text:"🎬 Filters",CallbackData:filterCallback(id,"all","all","all","all",0)}},
  {{Text:malayalamSubFilesLabel,CallbackData:filterCallback(id,"all","all","all","msub",0)}},
 }
}
func filterCallback(id,quality,language,season,kind string,page int)string{
 return fmt.Sprintf("flt|%s_%s_%s_%s_%s_%d",id,quality,language,season,kind,page)
}
func FilterSearch(bot *gotgbot.Bot, ctx *ext.Context) error {
 c := ctx.CallbackQuery
 data := callbackdata.FromString(c.Data)
 if len(data.Args) != 6 && len(data.Args) != 5 { _,_ = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text:"Invalid filter",ShowAlert:true}); return nil }
 id, q, l, season := data.Args[0], data.Args[1], data.Args[2], data.Args[3]
 kind:="all"
 pageArg:=4
 if len(data.Args)==6 {kind=data.Args[4];pageArg=5}
 validQ := map[string]bool{"all":true,"480p":true,"720p":true,"1080p":true,"2160p":true}
 validLanguage := l=="all" || captiontags.LanguageLabel(l)!=""
 validKind:=map[string]bool{"all":true,"video":true,"sub":true,"msub":true}
 page,err := strconv.Atoi(data.Args[pageArg])
 if err!=nil || !validQ[q] || !validLanguage || !validKind[kind] || page<0 { _,_ = c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Invalid filter",ShowAlert:true}); return nil }
 result,ok,err := _app.Cache.Autofilter.Get(id)
 if err!=nil || !ok { _,_ = c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Search expired. Search again.",ShowAlert:true}); return nil }
 if result.FromUser!=c.From.Id { _,_ = c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Only the search requester can filter results.",ShowAlert:true}); return nil }
 seasons:=availableSeasons(result.Files)
 validSeason:=season=="all"
 for _,n:=range seasons {if strconv.Itoa(n)==season {validSeason=true;break}}
 if !validSeason {_,_=c.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Unknown season",ShowAlert:true});return nil}
 matches:=matchingSubtitleFiles(result.Files,q,l,season,kind)
 if l!="all" && l==result.OriginalLanguage && (kind=="all" || kind=="video") {
  autofilter.SortEpisodesForQuery([]autofilter.Files{matches},result.Query)
 }
 var keyboard [][]gotgbot.InlineKeyboardButton
 keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:"🎞 Quality",CallbackData:"ignore"}})
 var qualityRow []gotgbot.InlineKeyboardButton
 for _, item := range []struct{code,label string}{{"all","All"},{"480p","480p"},{"720p","720p"},{"1080p","1080p"},{"2160p","4K"}} {
  label := item.label
  if q==item.code {label="✅ "+label}
  qualityRow=append(qualityRow,gotgbot.InlineKeyboardButton{Text:label,CallbackData:filterCallback(id,item.code,l,season,kind,0)})
 }
 keyboard=append(keyboard,qualityRow)
 heading:="🌐 Audio language"
 if kind=="sub" {heading="💬 Subtitle file language"}
 if kind=="msub" {heading="🌐 Audio / subtitle file language"}
 keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:heading,CallbackData:"ignore"}})
 var languageRow []gotgbot.InlineKeyboardButton
 for _, code := range append([]string{"all"}, captiontags.AudioCodes...) {
  label := captiontags.LanguageLabel(code)
  if code=="all" {label="All"}
  if l==code {label="✅ "+label}
  languageRow=append(languageRow,gotgbot.InlineKeyboardButton{Text:label,CallbackData:filterCallback(id,q,code,season,kind,0)})
  if len(languageRow)==4 {keyboard=append(keyboard,languageRow);languageRow=nil}
 }
 if len(languageRow)>0 {keyboard=append(keyboard,languageRow)}
 if len(seasons)>0 {
  keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:"📺 Season",CallbackData:"ignore"}})
  choices:=[]gotgbot.InlineKeyboardButton{{Text:"All Seasons",CallbackData:filterCallback(id,q,l,"all",kind,0)}}
  if season=="all" {choices[0].Text="✅ All Seasons"}
  keyboard=append(keyboard,choices)
  // Group the seasons into short rows to keep the Telegram keyboard readable.
  var row []gotgbot.InlineKeyboardButton
  for _,n:=range seasons {
   code:=strconv.Itoa(n)
   label:=fmt.Sprintf("S%02d",n)
   if season==code {label="✅ "+label}
   row=append(row,gotgbot.InlineKeyboardButton{Text:label,CallbackData:filterCallback(id,q,l,code,kind,0)})
   if len(row)==4 {keyboard=append(keyboard,row);row=nil}
  }
  if len(row)>0 {keyboard=append(keyboard,row)}
 }
 keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:"📁 File type",CallbackData:"ignore"}})
 // Two buttons per row make even long labels legible on mobile devices.
 choices:=[]struct{code,label string}{
  {"all","All Files"},{"video","🎬 Videos"},{"sub","📄 All Subtitles"},{"msub",malayalamSubFilesLabel},
 }
 for i:=0;i<len(choices);i+=2 {
  var row []gotgbot.InlineKeyboardButton
  for _,choice:=range choices[i:i+2] {
   label:=choice.label
   if kind==choice.code {label="✅ "+label}
   row=append(row,gotgbot.InlineKeyboardButton{Text:label,CallbackData:filterCallback(id,q,l,season,choice.code,0)})
  }
  keyboard=append(keyboard,row)
 }
 const perPage=8
 totalPages := (len(matches)+perPage-1)/perPage
 if totalPages==0 {totalPages=1}
 if page>=totalPages {page=totalPages-1}
 start:=page*perPage
 end:=start+perPage
 if end>len(matches) {end=len(matches)}
 if kind=="msub" {
  keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:malayalamSubFilesLabel,CallbackData:"ignore"}})
 } else if l!="all" && l==result.OriginalLanguage && (kind=="all" || kind=="video") {
  keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:originalLanguageLabel(l),Style:"primary",CallbackData:"ignore"}})
 }
 if len(matches)==0 {
  keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:"No files match these filters",CallbackData:"ignore"}})
 } else {
  keyboard=append(keyboard,matches[start:end].Process(c.Message.GetChat().Id,bot.Username,_app.Config)...)
 }
 var paging []gotgbot.InlineKeyboardButton
 if page>0 {paging=append(paging,gotgbot.InlineKeyboardButton{Text:"⬅️",CallbackData:filterCallback(id,q,l,season,kind,page-1)})}
 paging=append(paging,gotgbot.InlineKeyboardButton{Text:fmt.Sprintf("%d/%d • %d files",page+1,totalPages,len(matches)),CallbackData:"ignore"})
 if page+1<totalPages {paging=append(paging,gotgbot.InlineKeyboardButton{Text:"➡️",CallbackData:filterCallback(id,q,l,season,kind,page+1)})}
 keyboard=append(keyboard,paging)
 keyboard=append(keyboard,[]gotgbot.InlineKeyboardButton{{Text:"↩️ Original results",CallbackData:fmt.Sprintf("navg|%s_0",id)}})
 _,_,err=c.Message.EditReplyMarkup(bot,&gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup:gotgbot.InlineKeyboardMarkup{InlineKeyboard:keyboard}})
 if err!=nil { _app.Log.Warn("filter: edit markup failed",zap.Error(err)) }
 _,_=c.Answer(bot,nil)
 return nil
}
