import sqlite3
import json
from datetime import datetime


class Database:
    def __init__(self, db_path: str = "music.db"):
        self.db_path = db_path
        self._init_db()

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS songs (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    url          TEXT NOT NULL UNIQUE,
                    title        TEXT,
                    artist       TEXT,
                    genre        TEXT,
                    thumbnail    TEXT,
                    platform     TEXT,
                    added_by_id  TEXT NOT NULL,
                    added_by     TEXT NOT NULL,
                    added_at     TEXT NOT NULL,
                    tags         TEXT DEFAULT '[]'
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_platform ON songs(platform)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_genre ON songs(genre)")
            # 동적 Few-shot용 컬럼 추가 (기존 DB 호환)
            try:
                conn.execute("ALTER TABLE songs ADD COLUMN bpm REAL")
            except Exception:
                pass

    def add_song(self, *, url, title, artist, genre, thumbnail, platform,
                 user_id, user_name, tags=None, bpm=None):
        with self._conn() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO songs
                    (url, title, artist, genre, thumbnail, platform, added_by_id, added_by, added_at, tags, bpm)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (url, title, artist, genre, thumbnail, platform,
                  str(user_id), user_name, datetime.now().strftime("%Y-%m-%d %H:%M"),
                  json.dumps(tags or [], ensure_ascii=False), bpm))
            return conn.execute("SELECT changes()").fetchone()[0] > 0

    def find_similar(self, genre: str, bpm: float | None, limit: int = 3) -> list:
        """동적 Few-shot용: 장르·BPM이 비슷한 과거 곡 반환."""
        with self._conn() as conn:
            if bpm and bpm > 0:
                rows = conn.execute("""
                    SELECT title, artist, genre, tags FROM songs
                    WHERE genre != 'Unknown' AND genre = ?
                      AND bpm IS NOT NULL AND ABS(bpm - ?) < 40
                    ORDER BY RANDOM() LIMIT ?
                """, (genre, bpm, limit)).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            # BPM 없거나 결과 없으면 같은 장르만
            rows = conn.execute("""
                SELECT title, artist, genre, tags FROM songs
                WHERE genre != 'Unknown' AND genre = ?
                ORDER BY RANDOM() LIMIT ?
            """, (genre, limit)).fetchall()
            return [dict(r) for r in rows]

    def is_duplicate(self, url: str) -> bool:
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM songs WHERE url=?", (url,)).fetchone() is not None

    def get_songs(self, limit=5, offset=0, platform=None):
        with self._conn() as conn:
            if platform:
                rows = conn.execute("""
                    SELECT id, url, title, artist, genre, platform, added_by, added_at, tags
                    FROM songs WHERE platform=? ORDER BY added_at DESC LIMIT ? OFFSET ?
                """, (platform, limit, offset)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, url, title, artist, genre, platform, added_by, added_at, tags
                    FROM songs ORDER BY added_at DESC LIMIT ? OFFSET ?
                """, (limit, offset)).fetchall()
            return [dict(r) for r in rows]

    def count(self, platform=None) -> int:
        with self._conn() as conn:
            if platform:
                return conn.execute("SELECT COUNT(*) FROM songs WHERE platform=?", (platform,)).fetchone()[0]
            return conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]

    def search(self, query: str) -> list:
        with self._conn() as conn:
            p = f"%{query}%"
            rows = conn.execute("""
                SELECT id, url, title, artist, genre, platform, added_by, added_at, tags
                FROM songs
                WHERE title LIKE ? OR artist LIKE ? OR genre LIKE ? OR tags LIKE ?
                ORDER BY added_at DESC LIMIT 10
            """, (p, p, p, p)).fetchall()
            return [dict(r) for r in rows]

    def random(self) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("""
                SELECT id, url, title, artist, genre, platform, added_by, added_at, tags
                FROM songs ORDER BY RANDOM() LIMIT 1
            """).fetchone()
            return dict(row) if row else None

    def delete(self, song_id: int, user_id: str) -> bool:
        with self._conn() as conn:
            conn.execute("DELETE FROM songs WHERE id=? AND added_by_id=?", (song_id, str(user_id)))
            return conn.execute("SELECT changes()").fetchone()[0] > 0

    def clear_user(self, user_id: str) -> int:
        with self._conn() as conn:
            conn.execute("DELETE FROM songs WHERE added_by_id=?", (str(user_id),))
            return conn.execute("SELECT changes()").fetchone()[0]

    def clear_all(self) -> int:
        with self._conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
            conn.execute("DELETE FROM songs")
            conn.execute("DELETE FROM sqlite_sequence WHERE name='songs'")
            return count

    def stats(self) -> dict:
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
            genres = conn.execute("""
                SELECT genre, COUNT(*) n FROM songs
                WHERE genre IS NOT NULL AND genre NOT IN ('', 'Unknown')
                GROUP BY genre ORDER BY n DESC LIMIT 5
            """).fetchall()
            platforms = conn.execute("""
                SELECT platform, COUNT(*) n FROM songs GROUP BY platform ORDER BY n DESC
            """).fetchall()
            top_users = conn.execute("""
                SELECT added_by, COUNT(*) n FROM songs GROUP BY added_by ORDER BY n DESC LIMIT 5
            """).fetchall()
            return {
                "total": total,
                "genres": [(r[0], r[1]) for r in genres],
                "platforms": [(r[0], r[1]) for r in platforms],
                "top_users": [(r[0], r[1]) for r in top_users],
            }
