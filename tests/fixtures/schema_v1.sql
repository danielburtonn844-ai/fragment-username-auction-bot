CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS names(
  name TEXT PRIMARY KEY,
  status TEXT DEFAULT '',
  minbid INTEGER DEFAULT 0,
  buy INTEGER DEFAULT 0,
  end_at TEXT DEFAULT '',
  is_word INTEGER DEFAULT 0,
  py TEXT DEFAULT '',
  zh TEXT DEFAULT '',
  first_seen INTEGER,
  last_seen INTEGER,
  updated_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_names_status ON names(status, minbid);
CREATE TABLE IF NOT EXISTS price_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ts INTEGER,
  status TEXT, minbid INTEGER, buy INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ph_name ON price_history(name, ts);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, name TEXT, etype TEXT,
  old_price INTEGER DEFAULT 0, new_price INTEGER DEFAULT 0, extra TEXT DEFAULT '',
  fp TEXT UNIQUE, sent INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_sent ON events(sent, id);
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_seen INTEGER,
  last_seen INTEGER, blocked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS targets(
  chat_id TEXT PRIMARY KEY, title TEXT, kind TEXT DEFAULT 'broadcast',
  enabled INTEGER DEFAULT 1, added_by INTEGER, added_at INTEGER
);
CREATE TABLE IF NOT EXISTS force_join(
  chat_id TEXT PRIMARY KEY, title TEXT, username TEXT, invite_link TEXT
);
CREATE TABLE IF NOT EXISTS broadcast_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, chat_id TEXT,
  event_id INTEGER, message_id INTEGER, ok INTEGER, err TEXT
);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, actor INTEGER,
  action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS scans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT,
  duration_ms INTEGER, requests INTEGER, rows INTEGER, events INTEGER, error TEXT
);
CREATE TABLE IF NOT EXISTS soon_sent(name TEXT, mark TEXT, PRIMARY KEY(name, mark));
CREATE TABLE IF NOT EXISTS preload_state(k TEXT PRIMARY KEY, v TEXT);
