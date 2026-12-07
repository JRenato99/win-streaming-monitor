import sqlite3
from config import DB_PATH, SILENCE_LUFS, logger

def init_db():
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                channel TEXT,
                zapping_ms REAL,
                black_screen_percentage REAL,
                loudness_lufs REAL,
                resolution_width INTEGER,
                resolution_height INTEGER,
                av_drift_ms REAL
            )
        ''')

        # Migration: add av_drift_ms to pre-existing databases that lack it.
        cursor.execute("PRAGMA table_info(metrics)")
        cols = {row[1] for row in cursor.fetchall()}
        if 'av_drift_ms' not in cols:
            cursor.execute('ALTER TABLE metrics ADD COLUMN av_drift_ms REAL')

        # Migration: buffer_ms -> zapping_ms. The old name measured channel-switch
        # time but was called "buffer", which reads as mid-playback re-buffering
        # (a different thing the project doesn't measure). Renamed to match what
        # it actually is, keeping existing historical data.
        if 'buffer_ms' in cols and 'zapping_ms' not in cols:
            cursor.execute('ALTER TABLE metrics RENAME COLUMN buffer_ms TO zapping_ms')

        # Migration: silence used to be stored as -inf (invalid JSON).
        cursor.execute('UPDATE metrics SET loudness_lufs = ? WHERE loudness_lufs < ?',
                       (SILENCE_LUFS, SILENCE_LUFS))

        conn.commit()
        conn.close()
        logger.info("Database initialized successfully.")
    except Exception as e:
        logger.error(f"Error initializing database: {e}")

def insert_metric(data):
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO metrics (
                timestamp, channel, zapping_ms, black_screen_percentage,
                loudness_lufs, resolution_width, resolution_height, av_drift_ms
            ) VALUES (datetime('now', 'localtime'), ?, ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('channel'),
            data.get('zapping_ms'),
            data.get('black_screen_percentage'),
            data.get('loudness_lufs'),
            data.get('resolution_width'),
            data.get('resolution_height'),
            data.get('av_drift_ms')
        ))
        
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error inserting metric into DB: {e}")

# Initialize DB on import
init_db()
