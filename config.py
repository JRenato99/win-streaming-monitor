import os
import logging
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# --- Logging Configuration ---
# Create a specific logger for the application
logger = logging.getLogger('WinStreamingMonitor')
logger.setLevel(logging.INFO)

# File handler for monitor.log
fh = logging.FileHandler('monitor.log')
fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
logger.addHandler(fh)

# Optional: also log to console for user visibility
ch = logging.StreamHandler()
ch.setFormatter(logging.Formatter('%(asctime)s - %(message)s', datefmt='%H:%M:%S'))
logger.addHandler(ch)

# --- Credentials ---
WIN_EMAIL = os.getenv('WIN_EMAIL', '')
WIN_PASSWORD = os.getenv('WIN_PASSWORD', '')
WIN_PROFILE = os.getenv('WIN_PROFILE', '')

# --- Telegram ---
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '')

# --- Thresholds ---
MAX_BUFFER_MS = int(os.getenv('MAX_BUFFER_MS', 3000))
MIN_LOUDNESS_LUFS = float(os.getenv('MIN_LOUDNESS_LUFS', -30.0))
BLACK_SCREEN_PERCENTAGE = float(os.getenv('BLACK_SCREEN_PERCENTAGE', 5.0))

# --- File Paths ---
CHANNELS_CSV = 'canales.csv'
DB_PATH = 'metrics.db'
