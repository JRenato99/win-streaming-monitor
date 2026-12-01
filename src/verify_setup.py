import sys
import os

print(f"Python version: {sys.version}")

try:
    import playwright
    print("Playwright is installed.")
except ImportError:
    print("Playwright is NOT installed.")

try:
    import cv2
    print("OpenCV is installed.")
except ImportError:
    print("OpenCV is NOT installed.")

try:
    import pyloudnorm
    print("pyloudnorm is installed.")
except ImportError:
    print("pyloudnorm is NOT installed.")

# Test database initialization
try:
    from database import init_db, insert_metric
    init_db()
    print("Database initialization successful.")
    
    test_data = {
        'channel': 'Test Channel',
        'zapping_ms': 1500.5,
        'black_screen_percentage': 2.3,
        'loudness_lufs': -24.1,
        'resolution_width': 1280,
        'resolution_height': 720
    }
    insert_metric(test_data)
    print("Database insert test successful.")
except Exception as e:
    print(f"Database test FAILED: {e}")

# Test config loading
try:
    import config
    print(f"Config loaded. WIN_EMAIL: {config.WIN_EMAIL}")
except Exception as e:
    print(f"Config loading FAILED: {e}")
