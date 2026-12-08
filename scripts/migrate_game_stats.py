"""Copy game_stats.sqlite3 into Postgres table game_playtime_dec2026, merging every game
that was split across Discord application IDs. Run once with the bot stopped.
The SQLite file is left untouched as a backup."""
import os
import sqlite3
import sys
from collections import defaultdict

import psycopg2
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

from cogs.game_stats import FIXED_TITLES, clean_title, game_key  # noqa: E402
from stats import SCHEMA  # noqa: E402

source = sqlite3.connect(f"file:{os.path.join(ROOT, 'game_stats.sqlite3')}?mode=ro", uri=True)
merged = defaultdict(float)
titles = defaultdict(lambda: defaultdict(float))
for member_id, title, seconds in source.execute("SELECT member_id, title, seconds FROM playtime"):
    title = clean_title(title)
    key = game_key(title)
    merged[member_id, key] += seconds
    titles[key][title] += seconds
best = {key: FIXED_TITLES.get(key) or max(names, key=names.get) for key, names in titles.items()}

pg = psycopg2.connect(database=os.getenv("POSTGRES_DB"), user=os.getenv("POSTGRES_USER"),
                      password=os.getenv("POSTGRES_PASSWORD"), host=os.getenv("POSTGRES_HOST"),
                      port=int(os.getenv("POSTGRES_PORT", 5432)), sslmode="require")
with pg, pg.cursor() as cur:
    for sql in SCHEMA:
        cur.execute(sql)
    cur.execute("SELECT COUNT(*) FROM game_playtime_dec2026")
    if cur.fetchone()[0]:
        sys.exit("game_playtime_dec2026 already has rows; not copying twice.")
    rows = [(member_id, key, best[key], seconds) for (member_id, key), seconds in merged.items()]
    cur.execute("""
        INSERT INTO game_playtime_dec2026 (member_id, game_key, title, seconds)
        SELECT * FROM unnest(%s::bigint[], %s::text[], %s::text[], %s::float8[])
    """, [list(column) for column in zip(*rows)])

old_rows, old_hours = source.execute("SELECT COUNT(*), SUM(seconds) / 3600 FROM playtime").fetchone()
print(f"SQLite: {old_rows} rows, {old_hours:.1f} h")
print(f"Postgres: {len(rows)} rows, {sum(merged.values()) / 3600:.1f} h, {len(best)} games")
