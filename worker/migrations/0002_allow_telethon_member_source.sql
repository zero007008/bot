-- Expand members.source to include MTProto/Telethon full-scan records.
-- Data-preserving rebuild: existing rows and indexes are retained.
CREATE TABLE members_new (
  chat_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  first_name TEXT NOT NULL DEFAULT '',
  last_name TEXT NOT NULL DEFAULT '',
  is_bot INTEGER NOT NULL DEFAULT 0 CHECK(is_bot IN (0,1)),
  source TEXT NOT NULL DEFAULT 'bot_api' CHECK(source IN ('bot_api','verified_import','telethon')),
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  PRIMARY KEY(chat_id,user_id),
  FOREIGN KEY(chat_id) REFERENCES bot_groups(chat_id) ON DELETE CASCADE
);

INSERT INTO members_new (
  chat_id,user_id,name,username,first_name,last_name,is_bot,source,first_seen,last_seen
)
SELECT
  chat_id,user_id,name,username,first_name,last_name,is_bot,source,first_seen,last_seen
FROM members;

DROP TABLE members;
ALTER TABLE members_new RENAME TO members;

CREATE INDEX idx_members_last_seen ON members(chat_id,last_seen DESC);
CREATE INDEX idx_members_user ON members(user_id);
