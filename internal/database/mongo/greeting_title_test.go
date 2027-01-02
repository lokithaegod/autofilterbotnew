package mongo

import (
	"context"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"os"
	"testing"
	"time"
)

func TestGreetingSearch(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated MongoDB")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cl, e := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27189"))
	if e != nil {
		t.Fatal(e)
	}
	defer cl.Disconnect(ctx)
	db := cl.Database("test_greeting_" + primitive.NewObjectID().Hex())
	defer db.Drop(ctx)
	col := db.Collection("files")
	check := func(want int64) {
		t.Helper()
		n, e := col.CountDocuments(ctx, candidateMovieFilter("hello", "2007"))
		if e != nil || n != want {
			t.Fatal(n, e)
		}
	}
	for _, name := range []string{"Say Hello For Me (2007) 720p WEBRip.mkv", "Hello 2008.mkv", "Hello Brother 2007.mkv", "Hello 20070.mkv", "Hello Malayalam 2009.mkv", "Hello Brother.mkv"} {
		if _, e := col.InsertOne(ctx, bson.M{"file_name": name, "original_file_name": name}); e != nil {
			t.Fatal(e)
		}
	}
	check(0)
	for _, name := range []string{"Hello Malayalam 720p.mkv", "Hello.mkv", "Hello 2007 Malayalam", "[CC].Hello.(2007).mkv", "@cine_budd_y.Hello.2007.1080p.mkv"} {
		if _, e := col.InsertOne(ctx, bson.M{"file_name": name}); e != nil {
			t.Fatal(e)
		}
	}
	check(5)
}
