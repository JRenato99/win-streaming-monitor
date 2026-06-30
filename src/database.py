import sqlite3
from config import DB_PATH, logger

def init_db():
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                channel TEXT,
                buffer_ms REAL,
                black_screen_percentage REAL,
                loudness_lufs REAL,
                resolution_width INTEGER,
                resolution_height INTEGER
            )
        ''')
        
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
                timestamp, channel, buffer_ms, black_screen_percentage, 
                loudness_lufs, resolution_width, resolution_height
            ) VALUES (datetime('now', 'localtime'), ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('channel'),
            data.get('buffer_ms'),
            data.get('black_screen_percentage'),
            data.get('loudness_lufs'),
            data.get('resolution_width'),
            data.get('resolution_height')
        ))
        
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error inserting metric into DB: {e}")

# Initialize DB on import
init_db()
