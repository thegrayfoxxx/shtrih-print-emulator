"""Persistent product and message tables for a virtual scale."""

import sqlite3
from contextlib import closing


# Number of PLUs, number of messages, lines per message (command D5h).
LAYOUTS = (
    (22700, 0, 0),
    (13700, 4000, 4),
    (4900, 4000, 8),
    (2900, 2900, 12),
    (1800, 1800, 20),
    (1200, 1200, 30),
)


class Catalog:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (
                    name TEXT PRIMARY KEY, value INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS products (
                    plu INTEGER PRIMARY KEY, code INTEGER NOT NULL, data BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS products_code ON products(code, plu);
                CREATE TABLE IF NOT EXISTS messages (
                    number INTEGER, line INTEGER, data BLOB NOT NULL,
                    PRIMARY KEY (number, line)
                );
            """)

    def close(self):
        self.db.close()

    def get_setting(self, name, default=0):
        row = self.db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return default if row is None else row[0]

    def set_setting(self, name, value):
        self.db.execute(
            "INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
            (name, value),
        )

    @property
    def capacity(self):
        return LAYOUTS[self.get_setting("layout")]

    def set_layout_if_empty(self, layout):
        # A writer transaction keeps the emptiness check and change together.
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('layout', 0)")
            occupied = self.db.execute("""
                SELECT EXISTS (SELECT 1 FROM products) OR EXISTS (SELECT 1 FROM messages)
            """).fetchone()[0]
            if occupied:
                return False
            self.set_setting("layout", layout)
        return True

    def clear(self):
        self.db.execute("DELETE FROM products")
        self.db.execute("DELETE FROM messages")
        self.set_setting("products_cleared", 1)

    def write_product(self, plu, code, data):
        self.db.execute("""
            INSERT INTO products VALUES (?, ?, ?)
            ON CONFLICT(plu) DO UPDATE SET code = excluded.code, data = excluded.data
        """, (plu, code, data))
        self.db.execute("DELETE FROM settings WHERE name = 'products_cleared'")

    def read_product(self, plu):
        row = self.db.execute("SELECT data FROM products WHERE plu = ?", (plu,)).fetchone()
        return None if row is None else row[0]

    def clear_product(self, plu):
        self.db.execute("DELETE FROM products WHERE plu = ?", (plu,))

    def find_product(self, code):
        row = self.db.execute(
            "SELECT plu FROM products WHERE code = ? ORDER BY plu LIMIT 1", (code,),
        ).fetchone()
        return None if row is None else row[0]

    def first_free(self):
        candidate = 1
        with closing(self.db.execute("SELECT plu FROM products ORDER BY plu")) as rows:
            for (plu,) in rows:
                if candidate != plu:
                    break
                candidate += 1
        return candidate

    def write_message(self, number, line, data):
        self.db.execute("""
            INSERT INTO messages VALUES (?, ?, ?)
            ON CONFLICT(number, line) DO UPDATE SET data = excluded.data
        """, (number, line, data))

    def read_message(self, number, line):
        row = self.db.execute(
            "SELECT data FROM messages WHERE number = ? AND line = ?", (number, line),
        ).fetchone()
        return b" " * 50 if row is None else row[0]
