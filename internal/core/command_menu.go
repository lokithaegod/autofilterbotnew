package core

import (
 "fmt"
 "time"

 "github.com/PaulSonOfLars/gotgbot/v2"
 "github.com/PaulSonOfLars/gotgbot/v2/ext"
 "go.uber.org/zap"
)

var publicBotCommands = []gotgbot.BotCommand{
 {Command:"start", Description:"Start the bot"},
 {Command:"help", Description:"How to search and receive files"},
 {Command:"howtodownload",Description:"Step-by-step download instructions"},
 {Command:"browse", Description:"Browse movies, series and files"},
 {Command:"find", Description:"Advanced file search"},
 {Command:"movie", Description:"Movie information"},
 {Command:"about", Description:"About the bot"},
}

var privateBotCommands = append(append([]gotgbot.BotCommand{},publicBotCommands...),
 gotgbot.BotCommand{Command:"myprofile",Description:"Membership, watchlist and episode alerts"},
 gotgbot.BotCommand{Command:"follow",Description:"Follow a series for new episodes"},
 gotgbot.BotCommand{Command:"mylist",Description:"Manage followed series"},
 gotgbot.BotCommand{Command:"donate",Description:"Optional support for Cine Buddy"},
 gotgbot.BotCommand{Command:"notify",Description:"Get an alert when a file is available"},
 gotgbot.BotCommand{Command:"alerts",Description:"List your pending availability alerts"},
 gotgbot.BotCommand{Command:"unnotify",Description:"Cancel an availability alert"},
)

var adminBotCommands = append(append([]gotgbot.BotCommand{},privateBotCommands...),
 gotgbot.BotCommand{Command:"analytics",Description:"Today, weekly and monthly analytics"},
 gotgbot.BotCommand{Command:"testalias",Description:"Compare saved alias and original results"},
 gotgbot.BotCommand{Command:"aliassuggestions",Description:"Review possible title aliases"},
 gotgbot.BotCommand{Command:"missingepisodes",Description:"Check for episode gaps in a season"},
 gotgbot.BotCommand{Command:"forwardstatus",Description:"Monitor, pause, resume or stop a transfer"},
 gotgbot.BotCommand{Command:"requests", Description:"Unavailable movie request dashboard"},
 gotgbot.BotCommand{Command:"captionaudit",Description:"Audit indexed video captions"},
 gotgbot.BotCommand{Command:"admin",Description:"Open my private admin menu"},
 gotgbot.BotCommand{Command:"dashboard",Description:"Private admin dashboard"},
 gotgbot.BotCommand{Command:"alive",Description:"Check uptime and bot status"},
 gotgbot.BotCommand{Command:"health",Description:"Test MongoDB and Telegram API health"},
 gotgbot.BotCommand{Command:"premiumstats",Description:"Premium members and approved donations"},
 gotgbot.BotCommand{Command:"revenue",Description:"Premium revenue and subscriber payments"},
 gotgbot.BotCommand{Command:"stats",Description:"Private bot usage statistics"},
 gotgbot.BotCommand{Command:"settings",Description:"Manage bot settings"},
 gotgbot.BotCommand{Command:"addalias",Description:"Add alternate title | indexed title"},
 gotgbot.BotCommand{Command:"aliases",Description:"List saved title aliases"},
 gotgbot.BotCommand{Command:"delalias",Description:"Remove an alternate title"},
 gotgbot.BotCommand{Command:"managefiles",Description:"Find, hide, restore or delete indexed files"},
 gotgbot.BotCommand{Command:"deletefile",Description:"Manage a file by its Telegram source post link"},
 gotgbot.BotCommand{Command:"index",Description:"Index channel files"},
 gotgbot.BotCommand{Command:"updateindex",Description:"Index new channel posts"},
 gotgbot.BotCommand{Command:"testnotify",Description:"Test a green Download button in this private chat"},
 gotgbot.BotCommand{Command:"senduser",Description:"Send one DM with /senduser USER_ID message or by reply"},
 gotgbot.BotCommand{Command:"broadcast",Description:"Admin broadcast"},
 gotgbot.BotCommand{Command:"addglobalfilter",Description:"Add keyword reply: keyword | text"},
 gotgbot.BotCommand{Command:"globalfilters",Description:"List saved global keyword replies"},
 gotgbot.BotCommand{Command:"addwelcomephoto",Description:"Reply to a photo to add welcome image"},
 gotgbot.BotCommand{Command:"listwelcomephotos",Description:"Count rotating welcome images"},
 gotgbot.BotCommand{Command:"duplicates",Description:"Read-only indexed duplicate report"},
)

// Telegram only displays admin commands in each configured admin's private chat.
// Server-side checks in every sensitive command remain essential: users can type
// commands manually even when they are absent from their menu.
func registerBotCommands(bot *gotgbot.Bot, adminIDs []int64, log *zap.Logger) {
 if _,err:=bot.SetMyCommands(publicBotCommands,&gotgbot.SetMyCommandsOpts{
  Scope:gotgbot.BotCommandScopeDefault{},
 });err!=nil {log.Warn("command menu: default registration failed",zap.Error(err))}
 if _,err:=bot.SetMyCommands(privateBotCommands,&gotgbot.SetMyCommandsOpts{
  Scope:gotgbot.BotCommandScopeAllPrivateChats{},
 });err!=nil {log.Warn("command menu: private registration failed",zap.Error(err))}
 for _,id:=range adminIDs {
  if id<=0 {continue}
  if _,err:=bot.SetMyCommands(adminBotCommands,&gotgbot.SetMyCommandsOpts{
   Scope:gotgbot.BotCommandScopeChat{ChatId:id},
  });err!=nil {log.Warn("command menu: admin registration failed",zap.Int64("admin",id),zap.Error(err))}
 }
}

func privateAdminOnly(bot *gotgbot.Bot,ctx *ext.Context) bool {
 if !_app.AuthAdmin(ctx) {return false}
 if ctx.EffectiveChat==nil || ctx.EffectiveChat.Type!="private" {
  if ctx.Message!=nil {_,_=ctx.Message.Reply(bot,"🔒 Please open my private chat to use this admin command.",nil)}
  if ctx.CallbackQuery!=nil {_,_=ctx.CallbackQuery.Answer(bot,&gotgbot.AnswerCallbackQueryOpts{Text:"Open the bot privately to view admin information",ShowAlert:true})}
  return false
 }
 return true
}

func AdminMenu(bot *gotgbot.Bot,ctx *ext.Context) error {
 if !privateAdminOnly(bot,ctx) {return nil}
 msg:="🔐 Admin menu\n\nUse the command menu or tap a button below. Only your configured ADMINS accounts can access these controls."
 keyboard:=gotgbot.InlineKeyboardMarkup{InlineKeyboard:[][]gotgbot.InlineKeyboardButton{
  {{Text:"📊 Analytics",CallbackData:"insight|1"},{Text:"Alias ideas",CallbackData:"insight|ideas"}},
  {{Text:"📊 Dashboard",CallbackData:"admenu|dashboard"},{Text:"💓 Alive",CallbackData:"admenu|alive"}},
  {{Text:"💰 Revenue",CallbackData:"rev|home|now|0|0"}},
  {{Text:"📈 Stats",CallbackData:"admenu|stats"},{Text:"⚙️ Settings",CallbackData:"admenu|settings"}},
  {{Text:"🩺 Health details",CallbackData:"admenu|health"},{Text:"🎬 Requests",CallbackData:"rq|list|1|pending|0|"}},
  {{Text:"📥 Index help",CallbackData:"admenu|index"},{Text:"📣 Broadcast help",CallbackData:"admenu|broadcast"}},
 }}
 _,err:=bot.SendMessage(ctx.EffectiveChat.Id,msg,&gotgbot.SendMessageOpts{ReplyMarkup:keyboard})
 return err
}

func Alive(bot *gotgbot.Bot,ctx *ext.Context) error {
 if !privateAdminOnly(bot,ctx) {return nil}
 msg:=fmt.Sprintf("✅ @%s is alive!\n⏱ Uptime: %s\n🔐 Admin access verified",bot.Username,time.Since(_app.StartTime).Truncate(time.Second))
 _,err:=bot.SendMessage(ctx.EffectiveChat.Id,msg,nil)
 return err
}

func AdminMenuCallback(bot *gotgbot.Bot,ctx *ext.Context) error {
 c:=ctx.CallbackQuery
 if !privateAdminOnly(bot,ctx) {return nil}
 _,_=c.Answer(bot,nil)
 switch c.Data {
 case "admenu|dashboard":
  return adminDashboardReply(bot,c.From.Id)
 case "admenu|alive":
  _,err:=bot.SendMessage(c.From.Id,fmt.Sprintf("✅ @%s is alive!\n⏱ Uptime: %s",bot.Username,time.Since(_app.StartTime).Truncate(time.Second)),nil)
  return err
 case "admenu|stats":
  return sendPrivateStats(bot,c.From.Id)
 case "admenu|health":
  _,err:=bot.SendMessage(c.From.Id,"🩺 Send /health to check Telegram API and MongoDB connectivity.",nil)
  return err
 case "admenu|settings":
  _,err:=bot.SendMessage(c.From.Id,"⚙️ Send /settings here to open the interactive admin panel.",nil)
  return err
 case "admenu|index":
  _,err:=bot.SendMessage(c.From.Id,"📥 Send /index to start a channel batch, or forward the newest channel post to incrementally index files. You can also use /updateindex followed by a post link.",nil)
  return err
 case "admenu|broadcast":
  _,err:=bot.SendMessage(c.From.Id,"📣 Send /broadcast in this private chat to start a broadcast.",nil)
  return err
 }
 return nil
}
