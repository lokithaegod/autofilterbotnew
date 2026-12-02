package mongo

import (
 "context"

 "github.com/Jisin0/autofilterbot/internal/functions"
 "time"

 "go.mongodb.org/mongo-driver/bson"
 "go.mongodb.org/mongo-driver/mongo"
 "go.mongodb.org/mongo-driver/mongo/options"
)

// SetMalayalamCaptionTag records a MANUAL caption claim only. This never
// modifies existing Files documents or counts as verified timing evidence.
// Repeating a channel post with the same file unique ID is idempotent.
func (c *Client) SetMalayalamCaptionTag(uniqueID string, enabled bool) error {
 if uniqueID==""{return mongo.ErrNoDocuments}
 ctx,cancel:=context.WithTimeout(context.Background(),8*time.Second)
 defer cancel()
 coll:=c.db.Collection("MalayalamCaptionTags")
 if !enabled{
  _,err:=coll.DeleteOne(ctx,bson.M{"_id":uniqueID})
  return err
 }
 _,err:=coll.UpdateOne(ctx,bson.M{"_id":uniqueID},
  bson.M{"$set":bson.M{"manually_tagged":true}},
  options.Update().SetUpsert(true))
 return err
}

// FindMalayalamCaptionTags fetches tags for a bounded movie-result page.
// Missing IDs are explicitly untagged, not automatically compatible.
func (c *Client) FindMalayalamCaptionTags(uniqueIDs []string)(map[string]bool,error){
 ctx,cancel:=context.WithTimeout(context.Background(),8*time.Second)
 defer cancel()
 return c.FindMalayalamCaptionTagsContext(ctx, uniqueIDs)
}

func (c *Client) FindMalayalamCaptionTagsContext(ctx context.Context, uniqueIDs []string)(map[string]bool,error){
 tagged:=make(map[string]bool)
 if len(uniqueIDs)==0{return tagged,nil}
 cursor,err:=c.db.Collection("MalayalamCaptionTags").Find(ctx,
  bson.M{"_id":bson.M{"$in":uniqueIDs},"manually_tagged":true},
  options.Find().SetProjection(bson.M{"_id":1}))
 if err!=nil{return nil,err}
 defer cursor.Close(ctx)
 for cursor.Next(ctx){
  var doc struct{ID string `bson:"_id"`}
  if err:=cursor.Decode(&doc);err!=nil{return nil,err}
  tagged[doc.ID]=true
 }
 return tagged,cursor.Err()
}

// SetMalayalamCaptionTagForMedia bridges Telegram Bot API file_unique_id and
// older database file IDs (which can differ for independently indexed copies).
// No original file document is modified. Matching requires both the exact
// filename (raw or historical sanitized form) AND the exact byte size.
func (c *Client) SetMalayalamCaptionTagForMedia(uniqueID, filename string, size int64, enabled bool) (int,error) {
 if uniqueID==""{return 0,mongo.ErrNoDocuments}
 linked:=map[string]bool{uniqueID:true}
 if filename!=""&&size>0{
  variations:=[]string{filename,functions.RemoveSymbols(functions.RemoveExtension(filename))}
  // Old file rows can contain either a full file extension or sanitized name.
  filter:=bson.M{"file_name":bson.M{"$in":variations},"file_size":size}
  ctx,cancel:=context.WithTimeout(context.Background(),12*time.Second)
  defer cancel()
  for _,coll:=range c.fileCollection.allCollections{
   cursor,err:=coll.Find(ctx,filter,options.Find().SetProjection(bson.M{"_id":1}).SetLimit(100))
   if err!=nil{return 0,err}
   for cursor.Next(ctx){
    var row struct{ID string `bson:"_id"`}
    if err:=cursor.Decode(&row);err!=nil{cursor.Close(ctx);return 0,err}
    if row.ID!=""{linked[row.ID]=true}
   }
   err=cursor.Err()
   cursor.Close(ctx)
   if err!=nil{return 0,err}
  }
 }
 count:=0
 for candidate:=range linked{
  if err:=c.SetMalayalamCaptionTag(candidate,enabled);err!=nil{return count,err}
  count++
 }
 return count,nil
}



// TagIndexedMalayalamMedia marks only already-indexed records and reports
// whether anything changed. A repeat forward returns newlyTagged=0.
// Matching both name and byte size protects other releases from incorrect tags.
func (c *Client) TagIndexedMalayalamMedia(uniqueID, filename string, size int64) (matched, newlyTagged int, err error) {
 if uniqueID=="" || filename=="" || size<=0 {return 0,0,mongo.ErrNoDocuments}
 variations:=[]string{filename,functions.RemoveSymbols(functions.RemoveExtension(filename))}
 filter:=bson.M{"$or":[]bson.M{
  {"_id":uniqueID},
  {"file_name":bson.M{"$in":variations},"file_size":size},
 }}
 ctx,cancel:=context.WithTimeout(context.Background(),12*time.Second)
 defer cancel()
 indexed:=make(map[string]bool)
 for _,coll:=range c.fileCollection.allCollections{
  cursor,findErr:=coll.Find(ctx,filter,options.Find().SetProjection(bson.M{"_id":1}).SetLimit(100))
  if findErr!=nil{return 0,0,findErr}
  var matchedIDs []string
  for cursor.Next(ctx){
   var row struct{ID string `bson:"_id"`}
   if decodeErr:=cursor.Decode(&row);decodeErr!=nil {cursor.Close(ctx);return 0,0,decodeErr}
   if row.ID!="" {indexed[row.ID]=true;matchedIDs=append(matchedIDs,row.ID)}
  }
  cursorErr:=cursor.Err()
  cursor.Close(ctx)
  if cursorErr!=nil{return 0,0,cursorErr}
  if len(matchedIDs)>0 {
   // Historical rows can lack the extension. Preserve the forwarded source
   // name so a tagged subtitle archive remains an archive in search results.
   _,updateErr:=coll.UpdateMany(ctx,bson.M{
    "_id":bson.M{"$in":matchedIDs},"original_file_name":bson.M{"$in":bson.A{nil,""}},
   },bson.M{"$set":bson.M{"original_file_name":filename}})
   if updateErr!=nil{return 0,0,updateErr}
  }
 }
 matched=len(indexed)
 if matched==0{return 0,0,nil}
 ids:=make([]string,0,matched)
 for id:=range indexed{ids=append(ids,id)}
 tagged,tagErr:=c.FindMalayalamCaptionTags(ids)
 if tagErr!=nil{return matched,0,tagErr}
 for _,id:=range ids{
  if tagged[id]{continue}
  // This upsert is idempotent, including if two forwards race.
  if tagErr=c.SetMalayalamCaptionTag(id,true);tagErr!=nil{return matched,newlyTagged,tagErr}
  newlyTagged++
 }
 return matched,newlyTagged,nil
}
