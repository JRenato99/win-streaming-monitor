"""
Silent audio must never reach the dashboard as -inf (invalid JSON).
Run: .\\.venv\\Scripts\\python.exe src\\test_silence.py
Uses a temporary database; metrics.db is not touched.
"""
import json
import os
import sqlite3
import tempfile

import numpy as np
import soundfile as sf

import config

with tempfile.TemporaryDirectory() as tmp:
    config.DB_PATH = os.path.join(tmp, 'test.db')  # before importing database/server
    import database
    import metrics
    import server

    # 1. Measuring: silence gets the floor, normal audio is left alone.
    wav = os.path.join(tmp, 'a.wav')
    sf.write(wav, np.zeros((48000 * 3, 2)), 48000)
    assert metrics.analyze_loudness(wav) == config.SILENCE_LUFS
    tone = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(48000 * 3) / 48000)
    sf.write(wav, np.column_stack((tone, tone)), 48000)
    assert -30 < metrics.analyze_loudness(wav) < -10

    # 2. Rows stored as -inf by older versions are repaired by the migration.
    database.insert_metric({'channel': 'mute', 'loudness_lufs': float('-inf')})
    database.insert_metric({'channel': 'ok', 'loudness_lufs': -20.0})
    database.insert_metric({'channel': 'nodata', 'loudness_lufs': None})
    database.init_db()
    conn = sqlite3.connect(config.DB_PATH)
    got = dict(conn.execute('SELECT channel, loudness_lufs FROM metrics'))
    conn.close()
    assert got == {'mute': config.SILENCE_LUFS, 'ok': -20.0, 'nodata': None}, got

    # 3. The API answers strict JSON, and silence still raises an alert.
    def reject(token):
        raise AssertionError(f'invalid JSON constant: {token}')

    client = server.app.test_client()
    for url in ('/api/channels', '/api/history'):
        rows = json.loads(client.get(url).get_data(as_text=True), parse_constant=reject)
        assert len(rows) == 3, (url, rows)
        if url == '/api/channels':
            assert next(r for r in rows if r['channel'] == 'mute')['is_error']

print('SILENCE: OK')
