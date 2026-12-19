"""Database access for Atlas.

Every module opens its connections through connect(db), where db is either a
file path (Kevin's demo data by default) or the URI of a per-session in-memory
database built from a visitor's upload. Uploaded data never touches disk.
"""
import io
import sqlite3
import uuid

import pandas as pd

DEFAULT_DB = 'data/atlas.db'

MAX_UPLOAD_MB = 10
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
REQUIRED_COLUMNS = ['title', 'start_time', 'exercise_title', 'set_type', 'weight_lbs', 'reps']
KG_TO_LBS = 2.20462


def connect(db=DEFAULT_DB):
    """Open a connection to `db` (a file path or a 'file:' URI).

    check_same_thread=False because Streamlit may run a session's reruns on
    different threads.
    """
    return sqlite3.connect(db, uri=db.startswith('file:'), check_same_thread=False)


def to_iso(start_time):
    """Hevy dates ("28 Nov 2026, 13:57") -> ISO text that SQLite can sort and filter."""
    return pd.to_datetime(start_time, errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S')


def validate_hevy_csv(data):
    """Check an uploaded Hevy export. `data` is the file's bytes.

    Returns (df, None) on success or (None, message) with a message for the visitor.
    """
    if len(data) > MAX_UPLOAD_BYTES:
        return None, (f"This file is {len(data) / 1024 / 1024:.1f} MB. "
                      f"The limit is {MAX_UPLOAD_MB} MB.")
    if not data.strip():
        return None, "This file is empty. Export your workouts from Hevy and upload that CSV."
    try:
        df = pd.read_csv(io.BytesIO(data))
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError, ValueError):
        return None, ("This file couldn't be read as a CSV. In Hevy, go to Settings → Export & Import Data "
                      "→ Export Workouts, and upload the file it gives you.")

    # Hevy exports weight_kg instead of weight_lbs for lifters who use kilograms.
    if 'weight_lbs' not in df.columns and 'weight_kg' in df.columns:
        df['weight_lbs'] = (pd.to_numeric(df['weight_kg'], errors='coerce') * KG_TO_LBS).round(1)

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        return None, (f"This doesn't look like a Hevy workout export. It is missing these columns: "
                      f"{', '.join(missing)}.")

    for col in ('weight_lbs', 'reps'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['start_time'] = to_iso(df['start_time'])
    if df['start_time'].isna().all():
        return None, "None of the workout dates in this file could be read."
    df = df.dropna(subset=['start_time'])
    if not (df['set_type'] == 'normal').any():
        return None, "This file has no working sets (set_type 'normal'), so there is nothing to analyze."
    return df, None


class SessionDB:
    """A visitor's upload as an in-memory SQLite database, private to one session.

    An in-memory database exists only while a connection to it is open, so this
    object keeps one open (the anchor). Storing it in st.session_state ties the
    data's lifetime to the session: when Streamlit drops the session state, the
    anchor is closed and garbage-collected, and SQLite frees the database.
    close() frees it straight away.
    """

    def __init__(self, df, filename=''):
        self.uri = f'file:atlas_upload_{uuid.uuid4().hex}?mode=memory&cache=shared'
        self.filename = filename
        self.rows = len(df)
        self._anchor = connect(self.uri)
        df.to_sql('sets', self._anchor, if_exists='replace', index=False)
        # Empty tables so the notes and goals queries work unchanged.
        self._anchor.executescript("""
            CREATE TABLE goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exercise TEXT NOT NULL,
                target_weight REAL NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE athlete_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                note TEXT NOT NULL
            );
        """)
        self._anchor.commit()

    def close(self):
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None

    def __del__(self):
        self.close()
