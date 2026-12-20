CREATE TABLE apex_watchlist (
  user_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  added_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, symbol)
);
--> statement-breakpoint
CREATE TABLE apex_news_cache (
  symbol TEXT PRIMARY KEY NOT NULL,
  retrieved_at INTEGER NOT NULL,
  payload TEXT NOT NULL
);
