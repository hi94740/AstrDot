CREATE TABLE subscriptions (slot INTEGER PRIMARY KEY CHECK(slot=1), id TEXT NOT NULL, owner TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE turns (id TEXT PRIMARY KEY, owner TEXT NOT NULL, created INTEGER NOT NULL, drop_at INTEGER NOT NULL, request TEXT, reply TEXT, done INTEGER NOT NULL CHECK(done IN (0,1)));
CREATE INDEX turns_created ON turns(created);
CREATE INDEX turns_pending ON turns(done,drop_at);
