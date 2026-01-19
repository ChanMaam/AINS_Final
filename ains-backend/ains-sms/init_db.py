import sqlite3
from pathlib import Path

DB_PATH = "ains.db"       # same as in your .env (DB_PATH=ains.db)
SCHEMA_FILE = "schema.sql"

def main():
    schema_path = Path(SCHEMA_FILE)
    if not schema_path.exists():
        raise SystemExit(f"Schema file not found: {SCHEMA_FILE}")

    sql = schema_path.read_text(encoding="utf-8")

    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(sql)
        conn.commit()
        print(f"? Database '{DB_PATH}' initialized from '{SCHEMA_FILE}'.")
    finally:
        conn.close()

if __name__ == "__main__":
    main()
