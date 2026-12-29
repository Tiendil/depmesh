from sqlite_utils import Database, Migrations

migrations = Migrations("depmesh")


@migrations(name="create_check_records")
def create_check_records(db: Database) -> None:
    db.execute("CREATE TABLE catalog (id INTEGER PRIMARY KEY, word TEXT NOT NULL UNIQUE)")
    db.execute("""
        CREATE TABLE check_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            context_id INTEGER NOT NULL REFERENCES catalog(id),
            check_id INTEGER NOT NULL REFERENCES catalog(id),
            source_id INTEGER NOT NULL REFERENCES catalog(id),
            source_digest BLOB CHECK (source_digest IS NULL OR
                                      (typeof(source_digest) = 'blob' AND length(source_digest) = 32)),
            target_id INTEGER NOT NULL REFERENCES catalog(id),
            target_digest BLOB CHECK (target_digest IS NULL OR
                                      (typeof(target_digest) = 'blob' AND length(target_digest) = 32)),
            status_id INTEGER NOT NULL REFERENCES catalog(id),
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE (id, context_id, check_id, source_id, target_id)
        )
        """)
    # An empty blob cannot be a digest. It gives missing versions equality in the index.
    db.execute("""
        CREATE UNIQUE INDEX record_identity ON check_records (
            context_id, check_id, source_id, target_id, coalesce(source_digest, x''), coalesce(target_digest, x'')
        )
        """)
    db.execute("CREATE INDEX check_records_by_target ON check_records (context_id, check_id, target_id, source_id)")
    db.execute("""
        CREATE TABLE current_records (
            context_id INTEGER NOT NULL,
            check_id INTEGER NOT NULL,
            source_id INTEGER NOT NULL,
            target_id INTEGER NOT NULL,
            record_id INTEGER NOT NULL UNIQUE,
            queued_at INTEGER,
            PRIMARY KEY (context_id, check_id, source_id, target_id),
            FOREIGN KEY (record_id, context_id, check_id, source_id, target_id)
                REFERENCES check_records (id, context_id, check_id, source_id, target_id) ON DELETE CASCADE
        )
        """)
    db.execute(
        "CREATE INDEX current_records_by_target ON current_records (context_id, check_id, target_id, source_id)"
    )
    db.execute("""
        CREATE TABLE check_reports (
            record_id INTEGER PRIMARY KEY REFERENCES check_records(id) ON DELETE CASCADE,
            report TEXT NOT NULL
        )
        """)
    db.execute("""
        CREATE TABLE action_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id INTEGER NOT NULL UNIQUE REFERENCES current_records(record_id) ON DELETE CASCADE,
            digest BLOB NOT NULL,
            processing_options TEXT NOT NULL
        )
        """)
