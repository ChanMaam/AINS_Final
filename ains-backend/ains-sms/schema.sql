PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS clients (
  client_code TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  phone       TEXT,
  email       TEXT,
  status      TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS messages_sent (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  client_code TEXT NOT NULL,
  channel     TEXT CHECK(channel IN ('SMS','Gmail','Both')) NOT NULL,
  email       TEXT,
  phone       TEXT,
  content     TEXT NOT NULL,
  status      TEXT,
  error       TEXT,
  created_at  TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  FOREIGN KEY (client_code) REFERENCES clients(client_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app_settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auto_reply_rules (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  enabled         INTEGER NOT NULL DEFAULT 1,
  match_client_id TEXT,
  match_contains  TEXT,
  reply_template  TEXT NOT NULL,
  created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_rules_enabled ON auto_reply_rules(enabled);
CREATE INDEX IF NOT EXISTS idx_rules_match_contains ON auto_reply_rules(match_contains);

CREATE TABLE IF NOT EXISTS incoming_messages (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  from_number     TEXT NOT NULL,
  client_code     TEXT,
  body            TEXT NOT NULL,
  received_at     TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  matched_rule_id TEXT,
  reply_sent      INTEGER NOT NULL DEFAULT 0,
  reply_text      TEXT,
  error           TEXT,
  FOREIGN KEY (client_code) REFERENCES clients(client_code) ON DELETE CASCADE,
  FOREIGN KEY (matched_rule_id) REFERENCES auto_reply_rules(id)
);

CREATE INDEX IF NOT EXISTS idx_incoming_received_at ON incoming_messages(received_at);
CREATE INDEX IF NOT EXISTS idx_incoming_from_number ON incoming_messages(from_number);
CREATE INDEX IF NOT EXISTS idx_incoming_matched_rule ON incoming_messages(matched_rule_id);

CREATE TABLE IF NOT EXISTS scheduled_messages (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  channel       TEXT CHECK(channel IN ('SMS','Gmail','Both')) NOT NULL,
  content       TEXT NOT NULL,
  subject       TEXT,
  recipients    TEXT NOT NULL,
  scheduled_for TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'scheduled',
  error         TEXT,
  created_at    TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  sent_at       TEXT
);

CREATE TABLE IF NOT EXISTS auth_users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  full_name     TEXT,
  is_admin      INTEGER NOT NULL DEFAULT 0,
  created_at    TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
