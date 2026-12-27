import unittest
from helpers.store_order import metadata, report_key, enqueue, activate, canonical


class Jobs:
    def __init__(self):
        self.docs = {}

    def find_one(self, query, projection=None, sort=None):
        if "_id" in query:
            return self.docs.get(query["_id"])
        items = [r for r in self.docs.values() if r.get("queued")]
        for field, direction in reversed(sort):
            items.sort(key=lambda r:r[field], reverse=direction < 0)
        return items[0] if items else None

    def update_one(self, query, update, upsert):
        doc = self.docs.setdefault(query["_id"], dict(query, **update["$setOnInsert"]))
        doc["fresh"] = max(doc.get("fresh",0),update["$max"]["fresh"])

    def delete_one(self, query):
        self.docs.pop(query["_id"], None)

    def replace_one(self, query, item, upsert):
        self.docs[query["_id"]] = item


def movie(title, lang="en"):
    return dict(title=title, original=lang, rows=[{"name":title}])


class Order(unittest.TestCase):
    def test_full_priority(self):
        db = Jobs()
        for name, lang in [("Zulu 2024","en"),("Beta 2025","ko"),("Alpha 2025","ja"),
                           ("Z 2025","en"),("A 2025","en"),("2 Days 2025","en")]:
            enqueue(db,movie(name,lang))
        enqueue(db,movie("New 1995"),urgent=True)
        for name in ["New 1995","2 Days 2025","A 2025","Z 2025","Beta 2025","Alpha 2025","Zulu 2024"]:
            job = activate(db)
            self.assertEqual(job["plan"]["title"],name)
            job["state"]="done"
        self.assertIsNone(activate(db))

    def test_interruption_and_recovery(self):
        db = Jobs()
        url = "https://phonofilm.cc/content/new-1"
        enqueue(db,movie("First 2026"))
        enqueue(db,movie("Old 2023"))
        active = activate(db)
        db.docs["feed_movie"]={"arrivals":[[url,123]]}
        enqueue(db,movie("New 2021"),url)
        enqueue(db,movie("New 2021"),url)
        self.assertIsNone(activate(db))
        active["state"]="done"
        restarted = Jobs()
        restarted.docs = db.docs
        next_job = activate(restarted)
        self.assertEqual(next_job["plan"]["title"],"New 2021")
        next_job["state"]="done"
        self.assertEqual(activate(restarted)["plan"]["title"],"Old 2023")

    def test_missing_metadata(self):
        self.assertEqual(metadata("1917")["year"],0)
        self.assertEqual(metadata("1917 (2019)")["year"],2019)
        self.assertEqual(metadata("Movie","ko",2020)["year"],2020)
        self.assertLess(metadata("Movie 2")["alpha"],metadata("movie 10")["alpha"])
        self.assertEqual([metadata("M",code)["language"] for code in
                          "en ko ja zh es fr ml ta hi de".split()],list(range(10)))

    def test_feed_key(self):
        self.assertLess(report_key(dict(label="Z 1989",fresh=1,url="a")),
                        report_key(dict(label="A 2026",fresh=0,url="b")))
        self.assertEqual(canonical("https://phonofilm.cc/content/x/?q=a"),"https://phonofilm.cc/content/x")
        with self.assertRaises(ValueError):
            canonical("https://example.org/content/foreign")
