from pathlib import Path

import psycopg


def main():
    migrations = Path(__file__).resolve().parents[1] / "db" / "migrations"
    with psycopg.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(421300)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for path in sorted(migrations.glob("*.sql")):
            if path.name not in applied:
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
                print(f"Applied {path.name}")


if __name__ == "__main__":
    main()
