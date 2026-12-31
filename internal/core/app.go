package core

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/signal"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/cache"
	"github.com/Jisin0/autofilterbot/internal/configpanel"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/index"
	"github.com/Jisin0/autofilterbot/pkg/autodelete"
	"github.com/Jisin0/autofilterbot/pkg/env"
	"github.com/Jisin0/autofilterbot/pkg/log"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/joho/godotenv"
	"go.uber.org/zap"
)

var _app *Core

// Core wraps various individual components of the app to orchestrate application processes.
type Core struct {
	app.App
	Ctx context.Context

	downloadSubscription downloadSubscription
	additionalURLsCount  int
	deliveryStarted      atomic.Bool
	polling              *pollingClient
	hook                 *telegramHook
}

// extendedHandler returns a handlers.Response that calls

// RunAppOptions wraps command-line arguments for app startup.
type RunAppOptions struct {
	MongodbURI         string
	LogLevel           string
	BotToken           string
	DisableConsoleLogs bool
}

// Run starts the application and initializes core components.
func Run(opts RunAppOptions) {
	err := godotenv.Load(".env") // config.env is supported bcuz other repos use it for some reason
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		fmt.Println("ERROR: load variables from .env file failed", err)
	}

	logLevel := opts.LogLevel
	if s := os.Getenv("LOG_LEVEL"); s != "" {
		logLevel = s
	}

	log.Initialize(logLevel, opts.DisableConsoleLogs)
	logger := log.Logger()
	authChannels, err := parseAuthChannels(os.Getenv("AUTH_CHANNEL"))
	if err != nil {
		logger.Fatal("invalid download subscription configuration", zap.Error(err))
	}

	botToken := opts.BotToken
	if s := os.Getenv("BOT_TOKEN"); s != "" {
		botToken = s
	}

	if botToken == "" {
		logger.Fatal("bot token not provided")
	}

	polling := &pollingClient{BotClient: &gotgbot.BaseBotClient{}}
	bot, err := gotgbot.NewBot(botToken, &gotgbot.BotOpts{BotClient: polling})
	if err != nil {
		logger.Fatal("create bot failed", zap.Error(err))
	}

	ctx, cancel := context.WithCancel(context.Background()) // all background jobs (tickers) must use this ctx

	mongodbUri := opts.MongodbURI
	if s := os.Getenv("MONGODB_URI"); s != "" {
		mongodbUri = s
	}

	if mongodbUri == "" {
		logger.Fatal("MONGODB_URI not provided. Set it as an environment variable or provide as a command line argument.")
	}

	databaseName := os.Getenv("DATABASE_NAME")
	collectionName := os.Getenv("COLLECTION_NAME")

	var additionalUri []string

	for i := 1; i <= 5; i++ { // attempts to fetch MONGODB_URI1 to MONGODB_URI5. //TODO: remove hardcoded limit after testing
		if s := os.Getenv(fmt.Sprintf("MONGODB_URI%d", i)); s != "" {
			additionalUri = append(additionalUri, s)
		}
	}

	mongoOpts := mongo.NewClientOpts{
		DatabaseName:        databaseName,
		FilesCollectionName: collectionName,
		AdditionalURLs:      additionalUri,
	}

	db, err := mongo.NewClient(ctx, mongodbUri, logger, mongoOpts)

	if err != nil {
		logger.Fatal("database setup failed", zap.Error(err))
	}

	appConfig, err := db.GetConfig(bot.Id)
	if err != nil {
		logger.Error("failed to load configs from db", zap.Error(err))
	}

	if appConfig.FileCollectionIndex != 0 {
		err = db.UpdateStorageCollection(appConfig.FileCollectionIndex)
		if err != nil {
			logger.Warn("setting custom storage collection failed, using default database", zap.Error(err))
		}
	}

	autodeleteManager, err := autodelete.NewManager(bot)
	if err != nil {
		logger.Error("autodelete module setup failed", zap.Error(err))
	}

	go autodeleteManager.Run(ctx, logger)

	_app = &Core{
		App: app.App{
			DB:           db,
			Config:       appConfig,
			Bot:          bot,
			Log:          logger,
			AutoDelete:   autodeleteManager,
			StartTime:    time.Now(),
			Cache:        cache.NewCache(),
			Admins:       env.Int64s("ADMINS"),
			IndexManager: index.NewManager(),
		},
		downloadSubscription: authChannels,
		Ctx:                  ctx,
		polling:              polling,
	}

	_app.additionalURLsCount = len(additionalUri)
	_app.ConfigPanel = configpanel.CreatePanel(_app)

	registerBotCommands(bot, _app.Admins, logger)

	dispatcher := SetupDispatcher(logger)
	var updater *ext.Updater
	if os.Getenv("RENDER_SERVICE_ID") == "srv-dc0r1767bikc73bktnf0" {
		if os.Getenv("PORT") == "" || !strings.EqualFold(bot.Username, "AutofilterMGbot") {
			logger.Fatal("invalid production webhook configuration")
		}
		_app.hook = newTelegramHook(botToken, bot, dispatcher)
		hookTarget.Store(_app.hook)
		go _app.monitorHook(ctx)
	} else {
		updater = ext.NewUpdater(dispatcher, &ext.UpdaterOpts{
			UnhandledErrFunc: func(err error) {
				logger.Debug("updater: unhandled error", zap.Error(err))
				time.Sleep(time.Second)
			},
		})

		err = updater.StartPolling(bot, botPollingOptions())
		if err != nil {
			logger.Fatal(
				"failed to start polling updates",
				zap.Error(err),
			)
		}

	}
	healthApp.Store(_app)
	_app.deliveryStarted.Store(true)
	logger.Info(fmt.Sprintf("@%s started successfully !", bot.Username))

	go _app.RestartActiveIndexOperations(ctx)
	go runAvailabilityAlerts(ctx, bot)
	go runRenewals(ctx, bot)
	go runRevenueReports(ctx, bot)
	go runSeriesAlerts(ctx, bot)
	go runMetrics(ctx)
	go restoreForwardJob(ctx, bot)
	go runRequestDashboard(ctx, bot)

	if appConfig.FileCollectionUpdater {
		_app.DB.RunCollectionUpdater(ctx, logger)
	}

	c := make(chan os.Signal, 1)
	signal.Notify(c, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(c)

	s := <-c // wait until an interrupt signal is received
	logger.Info("stopping app: interrupt signal received", zap.Any("signal", s))

	_app.deliveryStarted.Store(false)
	if updater != nil {
		updater.Stop()
	} else {
		hookTarget.Store(nil)
		_app.hook.drain()
	}

	cancel() // autodelete & mongo updater should stop with this
	waitForwardShutdown()
	_app.DB.Shutdown()
}

// AuthAdmin reports whether the user who sent the message is an admin or otherwise sends a warn message.
func (core *Core) AuthAdmin(ctx *ext.Context) bool {
	switch {
	case ctx.Message != nil:
		if !containsI64(_app.Admins, ctx.Message.From.Id) {
			ctx.Message.Reply(core.Bot, "<b>𝖮𝗇𝗅𝗒 𝖺𝗇 𝖺𝖽𝗆𝗂𝗇 𝖼𝖺𝗇 𝗎𝗌𝖾 𝗍𝗁𝖺𝗍 𝖼𝗈𝗆𝗆𝖺𝗇𝖽, 𝖯𝖾𝖺𝗌𝖺𝗇𝗍❗</b>", &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
			return false
		}
	case ctx.CallbackQuery != nil:
		if !containsI64(_app.Admins, ctx.CallbackQuery.From.Id) {
			ctx.CallbackQuery.Answer(_app.Bot, &gotgbot.AnswerCallbackQueryOpts{Text: "𝖮𝗇𝗅𝗒 𝖺𝗇 𝖺𝖽𝗆𝗂𝗇 𝖼𝖺𝗇 𝗎𝗌𝖾 𝗍𝗁𝖺𝗍 𝖼𝗈𝗆𝗆𝖺𝗇𝖽, 𝖯𝖾𝖺𝗌𝖺𝗇𝗍❗", ShowAlert: true})
			return false
		}
	default:
		_app.Log.Warn("authadmin: unsupported update received", zap.Int64("update_id", ctx.UpdateId))
		return false
	}

	return true
}

// RefreshConfig refetches the bot configs from db.
func (core *Core) RefreshConfig() {
	c, err := core.DB.GetConfig(core.Bot.Id)
	if err != nil {
		core.Log.Error("failed to refresh configs", zap.Error(err))
		return
	}

	core.Config = c
}

// RestartActiveIndexOperations restarts all active index operations.
func (c *Core) RestartActiveIndexOperations(ctx context.Context) {
	ops, err := c.DB.GetActiveIndexOperations()
	if err != nil {
		_app.Log.Debug("core: failed to fetch active index operations", zap.Error(err))
		return
	}

	if len(ops) == 0 {
		return
	}

	c.Log.Debug("core: restarting active index operations", zap.Int("num", len(ops)))

	for _, i := range ops {
		ctx, o := c.IndexManager.NewOperation(ctx, i, c.DB, c.Log, c.Bot)
		c.IndexManager.RunOperation(ctx, o)
	}
}

// GetAdditionalCollectionCount returns the number of additional db urls provided.
func (c *Core) GetAdditionalCollectionCount() int {
	return c.additionalURLsCount
}

func (c *Core) SetCollectionIndex(index int) {
	err := c.DB.UpdateStorageCollection(index)
	if err != nil {
		c.Log.Warn("core: failed to update collection index", zap.Error(err))
	}
}

func (c *Core) GetContext() context.Context {
	return c.Ctx
}

// App returns the initialized global app instance.
func Application() *Core {
	return _app
}

// LogUpdate prints update information to debug log.
func LogUpdate(bot *gotgbot.Bot, ctx *ext.Context) error {
	_app.Log.Debug(fmt.Sprintf("received %s update (%d)", ctx.GetType(), ctx.UpdateId))
	return nil
}

// containsI64 reports whether the given value is in a slice.
func containsI64(s []int64, val int64) bool {
	for _, i := range s {
		if i == val {
			return true
		}
	}
	return false
}

// pollingClient records valid getUpdates replies, including empty polls.
type pollingClient struct {
	gotgbot.BotClient
	lastSuccess atomic.Pointer[time.Time]
}

func (c *pollingClient) RequestWithContext(ctx context.Context, token, method string, params map[string]any, opts *gotgbot.RequestOpts) (json.RawMessage, error) {
	result, err := c.BotClient.RequestWithContext(ctx, token, method, params, opts)
	if method == "getUpdates" && err == nil {
		var updates []json.RawMessage
		if json.Unmarshal(result, &updates) == nil && updates != nil {
			now := time.Now()
			c.lastSuccess.Store(&now)
		}
	}
	return result, err
}

func (c *pollingClient) healthy(now time.Time) bool {
	last := c.lastSuccess.Load()
	return last != nil && now.Sub(*last) <= time.Minute
}

func botPollingOptions() *ext.PollingOpts {
	return &ext.PollingOpts{
		EnableWebhookDeletion: true,
		GetUpdatesOpts: &gotgbot.GetUpdatesOpts{
			Timeout:        25,
			RequestOpts:    &gotgbot.RequestOpts{Timeout: 35 * time.Second},
			AllowedUpdates: []string{"message", "channel_post", "edited_channel_post", "inline_query", "chosen_inline_result", "callback_query"},
		},
	}
}
