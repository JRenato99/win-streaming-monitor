import os
import sys
import subprocess

# Windows consoles default to cp1252 and choke on the ✅/❌ emojis below.
# Force UTF-8 on stdout where supported so the report prints cleanly.
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SRC_DIR)

def check_python_lib(name):
    try:
        __import__(name)
        return True, "OK"
    except ImportError as e:
        return False, str(e)

def check_binary(name):
    # For ffmpeg, resolve through config (system PATH or bundled imageio-ffmpeg).
    target = name
    if name == "ffmpeg":
        try:
            from config import FFMPEG_BIN
            target = FFMPEG_BIN
        except Exception:
            target = "ffmpeg"
    try:
        subprocess.run([target, "-version" if name == "ffmpeg" else "--version"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        suffix = "" if target == name else f" ({target})"
        return True, "OK" + suffix
    except FileNotFoundError:
        return False, "Not Found"

print("--- WIN TV MONITOR DOCTOR ---")

# 1. Python Libraries
libs = ["playwright", "cv2", "pyloudnorm", "soundfile", "dotenv", "requests", "numpy"]
print("\n[1] Checking Python Libraries:")
for lib in libs:
    ok, msg = check_python_lib(lib if lib != "dotenv" else "dotenv")
    status = "✅" if ok else "❌"
    print(f"  {status} {lib}: {msg}")

# 2. System Binaries / modules
print("\n[2] Checking System Binaries:")
# ffmpeg is an external binary (system PATH or bundled imageio-ffmpeg).
ok, msg = check_binary("ffmpeg")
print(f"  {'✅' if ok else '❌'} ffmpeg: {msg}")
# sqlite3 ships with Python as a module; the app uses it, not the CLI tool.
ok, msg = check_python_lib("sqlite3")
print(f"  {'✅' if ok else '❌'} sqlite3 (módulo Python): {msg}")

# 3. Project Files
data_files = [".env", "canales.csv"]
src_files = ["config.py", "database.py", "metrics.py", "monitor.py", "server.py", "browser.py"]
print("\n[3] Checking Project Files:")
for f in data_files:
    ok = os.path.exists(os.path.join(PROJECT_ROOT, f))
    print(f"  {'✅' if ok else '❌'} {f}")
for f in src_files:
    ok = os.path.exists(os.path.join(SRC_DIR, f))
    print(f"  {'✅' if ok else '❌'} src/{f}")

# 4. Environment Variables
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")
print("\n[4] Checking .env Content:")
if os.path.exists(ENV_PATH):
    with open(ENV_PATH, "r") as f:
        content = f.read()
        required = ["WIN_EMAIL", "WIN_PASSWORD", "WIN_PROFILE"]
        for r in required:
            if r in content:
                print(f"  ✅ {r} is set.")
            else:
                print(f"  ❌ {r} is MISSING in .env")
else:
    print("  ❌ .env file missing.")

print("\n--- END OF REPORT ---")
