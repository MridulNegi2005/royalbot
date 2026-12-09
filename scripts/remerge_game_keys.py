"""Re-key stored game rows after a change to clean_title or game_key, adding split rows
together. Safe to run more than once and while the bot runs, since the bot only writes the
new keys. Runs in one transaction."""
import os
import sys
from collections import defaultdict

import psycopg2
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

from cogs.game_stats import FIXED_TITLES, clean_title, game_key  # noqa: E402


def target(title):
    title = clean_title(title)
    key = game_key(title)
    return key, FIXED_TITLES.get(key, title)


pg = psycopg2.connect(database=os.getenv("POSTGRES_DB"), user=os.getenv("POSTGRES_USER"),
                      password=os.getenv("POSTGRES_PASSWORD"), host=os.getenv("POSTGRES_HOST"),
                      port=int(os.getenv("POSTGRES_PORT", 5432)), sslmode="require")
with pg, pg.cursor() as cur:
    for table, keys in (("game_playtime_dec2026", ("member_id",)), ("game_playtime", ("member_id",)),
                        ("game_daily", ("member_id", "day"))):
        cols = ", ".join(keys)
        cur.execute(f"SELECT {cols}, game_key, title, seconds FROM {table}")
        moves = [row for row in cur.fetchall() if target(row[-2])[0] != row[-3]]
        merged = defaultdict(float)
        for row in moves:
            new_key, new_title = target(row[-2])
            merged[(*row[:len(keys)], new_key, new_title)] += row[-1]
            where = " AND ".join(f"{c} = %s" for c in (*keys, "game_key"))
            cur.execute(f"DELETE FROM {table} WHERE {where}", (*row[:len(keys)], row[-3]))
        for (*ids, key, title), seconds in merged.items():
            cur.execute(f"""INSERT INTO {table} ({cols}, game_key, title, seconds) VALUES ({', '.join(['%s'] * (len(ids) + 3))})
                            ON CONFLICT ({cols}, game_key) DO UPDATE SET seconds = {table}.seconds + EXCLUDED.seconds""",
                        (*ids, key, title, seconds))
        print(f"{table}: moved {len(moves)} rows into {len(merged)}",
              sorted({(r[-2], target(r[-2])[1]) for r in moves})[:20])
    cur.execute("SELECT DISTINCT game_key, title FROM game_sessions")
    for key, title in cur.fetchall():
        new_key, new_title = target(title)
        if new_key != key:
            cur.execute("UPDATE game_sessions SET game_key = %s, title = %s WHERE game_key = %s AND title = %s",
                        (new_key, new_title, key, title))
            print(f"game_sessions: {title!r} -> {new_title!r}")
