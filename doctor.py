import os
import sys
import subprocess

def check_python_lib(name):
    try:
        __import__(name)
        return True, "OK"
    except ImportError as e:
        return False, str(e)

def check_binary(name):
    try:
        subprocess.run([name, "-version" if name == "ffmpeg" else "--version"], 
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return True, "OK"
    except FileNotFoundError:
        return False, "Not Found"

print("--- WIN TV MONITOR DOCTOR ---")

# 1. Python Libraries
libs = ["playwright", "cv2", "pyloudnorm", "soundfile", "dotenv", "requests", "numpy", "tkinter"]
print("\n[1] Checking Python Libraries:")
for lib in libs:
    ok, msg = check_python_lib(lib if lib != "dotenv" else "dotenv")
    status = "✅" if ok else "❌"
    print(f"  {status} {lib}: {msg}")

# 2. System Binaries
bins = ["ffmpeg", "sqlite3"]
print("\n[2] Checking System Binaries:")
for b in bins:
    ok, msg = check_binary(b)
    status = "✅" if ok else "❌"
    print(f"  {status} {b}: {msg}")

# 3. Project Files
files = [".env", "canales.csv", "config.py", "database.py", "metrics.py", "monitor.py", "gui.py"]
print("\n[3] Checking Project Files:")
for f in files:
    ok = os.path.exists(f)
    status = "✅" if ok else "❌"
    print(f"  {status} {f}")

# 4. Environment Variables
print("\n[4] Checking .env Content:")
if os.path.exists(".env"):
    with open(".env", "r") as f:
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
