from flask import Flask, render_template_string, jsonify, request, send_file, abort
import os
import sys
import json
import shutil
import signal
import sqlite3
import subprocess
import urllib.request
from config import PROJECT_ROOT, DB_PATH
# Thresholds are read as config.* attributes and refreshed from .env on each
# evaluation, so saving from the Config tab applies immediately (no restart).
import config
import database  # noqa: F401  runs schema/data migrations before serving
import logging

# Disable Flask default logging
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__)

# server.py lives in src/; monitor.py is launched from there too.
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
# Runtime data (.env, logs, db, browser profiles) lives at the project root.
BASE_DIR = PROJECT_ROOT
ENV_FILE = os.path.join(BASE_DIR, '.env')
STATUS_FILE = os.path.join(BASE_DIR, 'status.json')
LOG_FILE = os.path.join(BASE_DIR, 'monitor.log')

# --- Browser / monitor process control ---------------------------------------
# The monitor attaches (via CDP) to a *real* Edge that the user logs into, so WIN
# sees a normal browser (no automation fingerprint, navigator.webdriver=false).
# The dashboard drives the whole flow with buttons.
EDGE_DEBUG_PORT = int(os.getenv('EDGE_DEBUG_PORT', '9222'))
# Use 127.0.0.1 (not 'localhost') to avoid a ~2s IPv6 (::1) connect delay, since
# Edge's remote-debugging endpoint binds to IPv4 only.
CDP_ENDPOINT = f'http://127.0.0.1:{EDGE_DEBUG_PORT}'
EDGE_PROFILE = os.path.join(BASE_DIR, 'edge_profile')
WIN_URL = 'https://go.wintv.pe/'

# Tracks the monitor.py subprocess launched from the dashboard.
_procs = {'monitor': None}
MONITOR_PID_FILE = os.path.join(BASE_DIR, 'monitor.pid')


def _pid_alive(pid):
    """Cross-platform check whether a PID is a live process."""
    if sys.platform.startswith('win'):
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_monitor_pid():
    try:
        with open(MONITOR_PID_FILE) as f:
            return int(f.read().strip())
    except Exception:
        return None


def _clear_thumbs():
    """Drop every live thumbnail so the viewer can't show pre-restart frames."""
    n = 0
    try:
        for f in os.listdir(THUMBS_DIR):
            if f.startswith('slot_'):
                try:
                    os.remove(os.path.join(THUMBS_DIR, f))
                    n += 1
                except Exception:
                    pass
    except Exception:
        pass
    try:
        if os.path.exists(STATUS_FILE):
            os.remove(STATUS_FILE)
    except Exception:
        pass
    return n


def _cdp_pages():
    try:
        with urllib.request.urlopen(CDP_ENDPOINT + '/json/list', timeout=3) as r:
            return [t for t in json.load(r) if t.get('type') == 'page']
    except Exception:
        return []


def _close_extra_tabs():
    """
    Close every WIN tab but one. The monitor reopens the tabs it needs on its
    next cycle, which clears players that got stuck on a dead stream.

    Safe for the session: the login lives in the Edge profile's cookies, not in
    any particular tab, so keeping one tab is enough to stay authenticated.
    """
    pages = _cdp_pages()
    if len(pages) <= 1:
        return 0
    # Prefer keeping a tab already on the WIN portal.
    keep = next((p for p in pages if 'wintv.pe' in (p.get('url') or '')), pages[0])
    closed = 0
    for p in pages:
        if p.get('id') == keep.get('id'):
            continue
        try:
            urllib.request.urlopen(
                CDP_ENDPOINT + '/json/close/' + p['id'], timeout=3).read()
            closed += 1
        except Exception:
            pass
    return closed


def _stop_monitor():
    """Kill the monitor process tree. Returns True if something was running."""
    stopped = False
    pid = _read_monitor_pid()
    if pid and _pid_alive(pid):
        stopped = True
        try:
            if sys.platform.startswith('win'):
                # /T also kills the Playwright driver child; the user's Edge is a
                # separate process tree and is NOT affected.
                subprocess.run(['taskkill', '/PID', str(pid), '/F', '/T'],
                               capture_output=True)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    p = _procs.get('monitor')
    if p and p.poll() is None:
        stopped = True
        try:
            p.terminate()
            p.wait(timeout=5)
        except Exception:
            p.kill()
    _procs['monitor'] = None
    try:
        if os.path.exists(MONITOR_PID_FILE):
            os.remove(MONITOR_PID_FILE)
    except Exception:
        pass
    return stopped


def _start_monitor():
    """Spawn monitor.py in CDP mode. Returns (ok, message)."""
    env = os.environ.copy()
    env['CDP_ENDPOINT'] = CDP_ENDPOINT  # tells monitor.py to attach instead of launching
    try:
        _procs['monitor'] = subprocess.Popen(
            [sys.executable, os.path.join(SRC_DIR, 'monitor.py')],
            env=env, cwd=BASE_DIR,
        )
    except Exception as e:
        return False, f'No se pudo iniciar el monitor: {e}'
    return True, 'Monitor iniciado.'


def find_edge():
    """Locate the installed Microsoft Edge executable."""
    candidates = [
        os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'),
                     'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        os.path.join(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'),
                     'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        os.path.join(os.environ.get('LOCALAPPDATA', ''),
                     'Microsoft', 'Edge', 'Application', 'msedge.exe'),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return shutil.which('msedge') or shutil.which('microsoft-edge')


def is_browser_up():
    """True if a debuggable Edge is listening on the CDP port."""
    try:
        with urllib.request.urlopen(CDP_ENDPOINT + '/json/version', timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def is_monitor_running():
    # Source of truth is the PID lock file, so detection survives a dashboard
    # restart (the monitor is an independent process).
    pid = _read_monitor_pid()
    if pid and _pid_alive(pid):
        return True
    p = _procs.get('monitor')
    return bool(p and p.poll() is None)


ENV_DEFAULTS = {
    'MAX_ZAPPING_MS': str(config.MAX_ZAPPING_MS),
    'MIN_LOUDNESS_LUFS': str(config.MIN_LOUDNESS_LUFS),
    'BLACK_SCREEN_PERCENTAGE': str(config.BLACK_SCREEN_PERCENTAGE),
    'AV_SYNC_WARNING_MS': str(config.AV_SYNC_WARNING_MS),
    'AV_SYNC_CRITICAL_MS': str(config.AV_SYNC_CRITICAL_MS),
    'PARALLEL_CHANNELS': str(config.PARALLEL_CHANNELS),
}

# Live thumbnails written by the monitor (one PNG per parallel slot).
THUMBS_DIR = os.path.join(BASE_DIR, 'thumbnails')


def load_env():
    env_vars = dict(ENV_DEFAULTS)
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, val = line.split('=', 1)
                    env_vars[key] = val
    return env_vars

def save_env(env_vars):
    with open(ENV_FILE, 'w') as f:
        for key, val in env_vars.items():
            f.write(f"{key}={val}\n")

# Raw string on purpose: this holds JavaScript, and in a normal Python string a
# backslash escape like \n inside JS code or a comment is consumed by Python and
# emitted as a real newline, which silently breaks the whole inline script.
HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="utf-8">
    <title>WIN TV Monitor · QoE 24/7</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600;700&family=IBM+Plex+Sans+Condensed:wght@500;600;700&display=swap" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
    <style>
        :root, [data-theme="dark"] {
            --bg: #06100a;
            --bg-2: #0a1810;
            --card: #0a1811;
            --card-2: #0d1f14;
            --border: #1d3526;
            --text: #cfe8d8;
            --muted: #6f9480;
            --brand: #39ff6a;
            --cyan: #27d9c8;
            --green: #39ff6a;
            --red: #ff3b30;
            --amber: #ffb020;
            --grid-line: rgba(57,255,106,.05);
            --radius: 0px;
        }
        [data-theme="light"] {
            --bg: #eef1ea;
            --bg-2: #e3e8dd;
            --card: #e7ebe1;
            --card-2: #dde3d4;
            --border: #b9c6ae;
            --text: #16311f;
            --muted: #4c6354;
            --brand: #0f8a3c;
            --cyan: #0a7d72;
            --green: #0f8a3c;
            --red: #c23224;
            --amber: #946a0a;
            --grid-line: rgba(15,138,60,.06);
        }
        * { box-sizing: border-box; }
        body {
            margin: 0;
            background-color: var(--bg);
            background-image:
                linear-gradient(var(--grid-line) 1px, transparent 1px),
                linear-gradient(90deg, var(--grid-line) 1px, transparent 1px);
            background-size: 28px 28px;
            color: var(--text);
            font-family: 'IBM Plex Sans Condensed', -apple-system, 'Segoe UI', sans-serif;
            min-height: 100vh;
            -webkit-font-smoothing: antialiased;
            transition: background-color .35s ease, color .35s ease;
        }
        .mono { font-family: 'IBM Plex Mono', monospace; }
        .wrap { max-width: 1640px; margin: 0 auto; padding: 14px 24px 24px; }

        /* Header */
        header {
            display: flex; align-items: center; justify-content: space-between;
            gap: 16px; flex-wrap: wrap; margin-bottom: 12px;
            border-bottom: 2px solid var(--border); padding-bottom: 12px;
        }
        .brand { display: flex; align-items: center; gap: 14px; }
        .logo {
            width: 44px; height: 44px; border: 2px solid var(--brand); color: var(--brand);
            display: grid; place-items: center; font-weight: 700; font-size: 18px;
            font-family: 'IBM Plex Mono', monospace;
        }
        .brand h1 { margin: 0; font-size: 1.3rem; font-weight: 700; letter-spacing: -.01em; }
        .brand p { margin: 2px 0 0; font-size: .82rem; color: var(--muted); font-family: 'IBM Plex Mono', monospace; }
        .live {
            display: inline-flex; align-items: center; gap: 8px; font-family: 'IBM Plex Mono', monospace;
            color: var(--green); border: 1px solid var(--border);
            padding: 7px 12px; font-size: .8rem; font-weight: 600;
        }
        .dot { width: 8px; height: 8px; background: var(--green); position: relative; }
        .dot::after {
            content:''; position:absolute; inset:-4px;
            background: var(--green); opacity:.5; animation: pulse 1.6s infinite;
        }
        @keyframes pulse { 0%{transform:scale(.6);opacity:.6} 100%{transform:scale(2.2);opacity:0} }
        .header-right { display: flex; align-items: center; gap: 12px; }
        .theme-btn {
            width: 40px; height: 40px; cursor: pointer;
            background: var(--card); border: 1px solid var(--border); color: var(--text);
            font-size: 16px; display: grid; place-items: center; transition: .2s; font-family: inherit;
        }
        .theme-btn:hover { border-color: var(--brand); }

        /* Tabs */
        .tabs { display: flex; gap: 0; margin-bottom: 12px; border: 1px solid var(--border); width: fit-content; }
        .tab {
            border: none; border-right: 1px solid var(--border); background: transparent; color: var(--muted);
            padding: 9px 18px; cursor: pointer; font-size: .85rem;
            font-weight: 600; font-family: 'IBM Plex Mono', monospace; transition: .2s;
        }
        .tab:last-child { border-right: none; }
        .tab:hover { color: var(--text); }
        .tab.active { background: var(--brand); color: #06100a; }
        .pane { display: none; }
        .pane.active { display: block; }

        /* Cards & grid */
        .grid { display: grid; gap: 10px; }
        .g-4 { grid-template-columns: repeat(4, 1fr); }
        .g-5 { grid-template-columns: repeat(5, 1fr); }
        .g-3 { grid-template-columns: repeat(3, 1fr); }
        .g-2 { grid-template-columns: 1.6fr 1fr; }
        @media (max-width: 980px){ .g-4{grid-template-columns:repeat(2,1fr)} .g-5{grid-template-columns:repeat(3,1fr)} .g-3{grid-template-columns:1fr} .g-2{grid-template-columns:1fr} }
        @media (max-width: 560px){ .g-4{grid-template-columns:1fr} .g-5{grid-template-columns:repeat(2,1fr)} }
        .card {
            background: var(--card);
            border: 1px solid var(--border);
            padding: 13px 16px; position: relative; overflow: hidden;
            transition: background .35s ease, border-color .35s ease;
        }
        .card h3 { margin: 0 0 10px; font-size: .82rem; font-weight: 700; display:flex; align-items:center; gap:8px;
            font-family: 'IBM Plex Mono', monospace; color: var(--muted); }

        /* KPI cards */
        .card.kpi { padding: 10px 14px; border-left: 3px solid var(--border); }
        .kpi { display: flex; flex-direction: column; gap: 2px; }
        .kpi .ico { display: none; }
        .kpi .label { color: var(--muted); font-size: .7rem; font-weight: 600; font-family: 'IBM Plex Mono', monospace; }
        .kpi .value { font-size: 1.5rem; font-weight: 700; line-height: 1.1; font-family: 'IBM Plex Mono', monospace; }
        .kpi .unit { color: var(--muted); font-size: .78rem; font-weight: 600; font-family: 'IBM Plex Mono', monospace; }
        .tint-orange { border-left-color: var(--brand); } .tint-orange .value { color: var(--brand); }
        .tint-cyan { border-left-color: var(--cyan); } .tint-cyan .value { color: var(--cyan); }
        .tint-green { border-left-color: var(--green); } .tint-green .value { color: var(--green); }
        .tint-amber { border-left-color: var(--amber); } .tint-amber .value { color: var(--amber); }
        .tint-red { border-left-color: var(--red); } .tint-red .value { color: var(--red); }

        /* Live status strip */
        .status-strip { display: grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 14px; margin-bottom: 10px; }
        @media (max-width:760px){ .status-strip{grid-template-columns:1fr} }
        .status-strip .label { color: var(--muted); font-size: .72rem; font-weight: 600; font-family: 'IBM Plex Mono', monospace; }
        .status-strip .big { font-size: 1.05rem; font-weight: 700; margin-top: 3px; font-family: 'IBM Plex Mono', monospace; }
        .chan-name { color: var(--brand); }

        .badge { padding: 3px 10px; font-size: .74rem; font-weight: 700; display:inline-flex; align-items:center; gap:6px;
            font-family: 'IBM Plex Mono', monospace; border: 1px solid; }
        .badge.ok { color: var(--green); border-color: var(--green); }
        .badge.err { color: var(--red); border-color: var(--red); }

        canvas { max-width: 100%; }
        .chart-box { position: relative; height: 142px; }

        /* Logs */
        .logs {
            background: #040a06; border: 1px solid var(--border);
            padding: 12px 14px; height: 150px; overflow-y: auto;
            font-family: 'IBM Plex Mono', monospace; font-size: .78rem; line-height: 1.5;
            color: var(--green); white-space: pre-wrap; word-break: break-word;
        }
        .logs::-webkit-scrollbar{width:8px} .logs::-webkit-scrollbar-thumb{background:var(--border)}

        /* Table */
        .tbl-wrap { overflow-x: auto; border: 1px solid var(--border); }
        table { width: 100%; border-collapse: collapse; font-size: .86rem; }
        thead th {
            background: var(--card-2); color: var(--muted); text-align: left;
            padding: 11px 16px; font-weight: 600; font-size: .74rem; font-family: 'IBM Plex Mono', monospace;
            position: sticky; top: 0; border-bottom: 1px solid var(--border);
        }
        tbody td { padding: 11px 16px; border-top: 1px solid var(--border); font-family: 'IBM Plex Mono', monospace; }
        tbody tr { transition: background .15s; }
        tbody tr:hover { background: var(--card-2); }
        tbody tr.row-err { background: rgba(255,59,48,.07); }
        .toolbar { display:flex; gap:10px; align-items:center; margin-bottom:14px; flex-wrap:wrap;}
        .search {
            background: var(--bg-2); border: 1px solid var(--border); color: var(--text);
            padding: 9px 13px; font-family: 'IBM Plex Mono', monospace; font-size: .85rem; min-width: 240px; outline: none;
        }
        .search:focus { border-color: var(--brand); }

        /* Forms */
        .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
        @media (max-width:760px){ .form-grid{grid-template-columns:1fr} }
        .field { margin-bottom: 14px; }
        .field label { display:block; color: var(--muted); font-size: .78rem; font-weight: 600; margin-bottom: 6px; font-family: 'IBM Plex Mono', monospace; }
        .field input {
            width: 100%; background: var(--bg-2); border: 1px solid var(--border); color: var(--text);
            padding: 10px 13px; font-family: 'IBM Plex Mono', monospace; font-size: .88rem; outline: none; transition:.2s;
        }
        .field input:focus { border-color: var(--brand); }
        .btn {
            background: transparent; color: var(--brand); border: 1px solid var(--brand);
            padding: 9px 16px; font-weight: 600; font-size:.82rem; cursor:pointer;
            font-family: 'IBM Plex Mono', monospace; transition: .15s;
        }
        .btn:hover { background: var(--brand); color: #06100a; }
        .btn:disabled { opacity:.35; cursor:not-allowed; }
        .btn-2 { color: var(--cyan); border-color: var(--cyan); } .btn-2:hover { background: var(--cyan); color: #06100a; }
        .btn-danger { color: var(--red); border-color: var(--red); } .btn-danger:hover { background: var(--red); color: #06100a; }
        .btn-warn { color: var(--amber); border-color: var(--amber); } .btn-warn:hover { background: var(--amber); color: #06100a; }
        .control-row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
        .ctl-status { display:flex; gap:8px; margin-left:auto; flex-wrap:wrap; }
        .ctl-hint { color:var(--muted); font-size:.8rem; margin:10px 0 0; line-height:1.5; }
        .ctl-hint b { color: var(--text); }
        .reason { color: var(--amber); font-size: .72rem; margin-top: 5px; line-height: 1.35; max-width: 260px; font-family: 'IBM Plex Mono', monospace; }
        .legend { color: var(--muted); font-size: .8rem; line-height: 1.5; margin: 0 0 12px; }
        .legend b { color: var(--text); }
        .lg-item { display:inline-block; background: var(--bg-2); border:1px solid var(--border); padding:2px 8px; margin:0 3px; font-weight:600; color:var(--text); font-family: 'IBM Plex Mono', monospace; font-size: .78rem; }
        .section-title { color: var(--brand); font-size:.78rem; font-weight:700; margin: 4px 0 14px; font-family: 'IBM Plex Mono', monospace; border-bottom: 1px solid var(--border); padding-bottom: 6px; }
        .toast {
            position: fixed; bottom: 24px; right: 24px; background: var(--card); border:1px solid var(--green);
            color: var(--text); padding: 13px 20px; font-family: 'IBM Plex Mono', monospace; font-size: .85rem;
            transform: translateY(20px); opacity:0; transition:.3s; z-index:50;
        }
        .toast.show { transform:none; opacity:1; }

        /* Live viewer (parallel slots) */
        .thumb-tile { background: var(--bg-2); border:1px solid var(--border); overflow:hidden; border-top: 3px solid var(--border); }
        .thumb-tile .shot { position:relative; aspect-ratio:16/9; background:#000; }
        .thumb-tile .shot img { position:absolute; inset:0; width:100%; height:100%; object-fit:cover; display:block; }
        .thumb-tile .shot .empty { position:absolute; inset:0; display:grid; place-items:center; color:var(--muted); font-size:.78rem; font-family: 'IBM Plex Mono', monospace; text-align:center; padding: 0 10px; }
        .thumb-tile .cap { padding:7px 10px; font-size:.76rem; display:flex; justify-content:space-between; gap:8px; align-items:center; font-family: 'IBM Plex Mono', monospace; }
        .thumb-tile .cap b { color: var(--text); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
        .thumb-tile .cap span { color: var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
        .thumb-tile.ok { border-top-color: var(--green); }
        .thumb-tile.stale { border-top-color: var(--amber); }
        .thumb-tile.stale .cap span { color: var(--amber); }
        .thumb-tile .empty.warn { color: var(--amber); text-align:center; padding:0 10px; line-height:1.4; }
    </style>
</head>
<body>
<div class="wrap">
    <header>
        <div class="brand">
            <div class="logo">W</div>
            <div>
                <h1>WIN TV Monitor</h1>
                <p>Monitoreo sintético de señal / QoE-QoS 24h</p>
            </div>
        </div>
        <div class="header-right">
            <div class="live"><span class="dot"></span> EN AIRE <span id="hb">conectando…</span></div>
            <button id="theme-toggle" class="theme-btn" aria-label="Cambiar modo día/noche" title="Modo día / noche">◐</button>
        </div>
    </header>

    <div class="tabs">
        <button class="tab active" data-pane="dash">DASHBOARD</button>
        <button class="tab" data-pane="channels">CANALES</button>
        <button class="tab" data-pane="config">CONFIGURACION</button>
    </div>

    <!-- ===== DASHBOARD ===== -->
    <section class="pane active" id="dash">
        <!-- Control center -->
        <div class="card" style="margin-bottom:12px">
            <h3>CENTRO DE CONTROL</h3>
            <div class="control-row">
                <button class="btn" id="btn-browser" onclick="ctlBrowser()">1· Abrir navegador e iniciar sesión</button>
                <button class="btn btn-2" id="btn-start" onclick="ctlStart()">2· Iniciar monitoreo</button>
                <button class="btn btn-warn" id="btn-restart" onclick="ctlRestart()" title="Cierra las pestañas trabadas, limpia las miniaturas y vuelve a arrancar el monitor">Reiniciar análisis</button>
                <button class="btn btn-danger" id="btn-stop" onclick="ctlStop()">■ Detener</button>
                <button class="btn btn-danger" id="btn-browser-close" onclick="ctlBrowserClose()" title="Cierra solo el Edge de monitoreo (no tu Edge personal) para empezar de cero">Cerrar navegador</button>
                <div class="ctl-status">
                    <span class="badge" id="st-browser">Navegador: —</span>
                    <span class="badge" id="st-monitor">Monitor: —</span>
                </div>
            </div>
            <p class="ctl-hint" id="ctl-hint">
                <b>1.</b> Abre el navegador, inicia sesión en WIN y elige tu perfil. <b>2.</b> Pulsa «Iniciar monitoreo» (deja la ventana de Edge abierta).
                <br><b>¿Miniaturas congeladas o canales que no avanzan?</b> Pulsa <b>🔄 Reiniciar análisis</b>: cierra las pestañas trabadas, limpia las miniaturas y vuelve a arrancar el monitor sin cerrar tu sesión.
            </p>
        </div>

        <!-- KPIs -->
        <div class="grid g-4" style="margin-bottom:12px">
            <div class="card kpi tint-cyan">
                <div class="label">Canales monitoreados</div>
                <div class="value" id="k-total">—</div>
            </div>
            <div class="card kpi tint-green">
                <div class="label">Operativos</div>
                <div class="value" id="k-ok">—</div>
            </div>
            <div class="card kpi tint-red">
                <div class="label">Con alerta</div>
                <div class="value" id="k-err">—</div>
            </div>
            <div class="card kpi tint-orange">
                <div class="label">Zapping promedio</div>
                <div class="value"><span id="k-zapping">—</span> <span class="unit">ms</span></div>
            </div>
        </div>

        <!-- Live status -->
        <div class="card" style="margin-bottom:12px">
            <div class="status-strip">
                <div>
                    <div class="label">Canal actual</div>
                    <div class="big chan-name" id="val-channel">Esperando…</div>
                </div>
                <div>
                    <div class="label">Estado</div>
                    <div class="big" id="val-event">—</div>
                </div>
                <div>
                    <div class="label">Última actualización</div>
                    <div class="big" id="val-time" style="font-size:1rem">—</div>
                </div>
            </div>
            <div class="grid g-5" style="margin-top:6px">
                <div class="card kpi tint-orange" style="background:var(--bg-2)">
                    <div class="label">Zapping</div><div class="value" style="font-size:1.15rem"><span id="val-zapping">N/A</span> <span class="unit">ms</span></div>
                </div>
                <div class="card kpi tint-cyan" style="background:var(--bg-2)">
                    <div class="label">Loudness</div><div class="value" style="font-size:1.15rem"><span id="val-loudness">N/A</span> <span class="unit">LUFS</span></div>
                </div>
                <div class="card kpi tint-amber" style="background:var(--bg-2)">
                    <div class="label">Pantalla negra</div><div class="value" style="font-size:1.15rem"><span id="val-black">N/A</span> <span class="unit">%</span></div>
                </div>
                <div class="card kpi tint-green" style="background:var(--bg-2)">
                    <div class="label">Resolución</div><div class="value" style="font-size:1.15rem" id="val-res">N/A</div>
                </div>
                <div class="card kpi tint-red" style="background:var(--bg-2)">
                    <div class="label">Sync A/V</div><div class="value" style="font-size:1.15rem"><span id="val-avsync">N/A</span> <span class="unit">ms</span></div>
                </div>
            </div>
        </div>

        <!-- Charts -->
        <div class="grid g-2" style="margin-bottom:12px">
            <div class="card">
                <h3>TIEMPO DE ZAPPING (RECIENTES)</h3>
                <div class="chart-box"><canvas id="bufferChart"></canvas></div>
            </div>
            <div class="card">
                <h3>SALUD DE LA RED</h3>
                <div class="chart-box"><canvas id="healthChart"></canvas></div>
            </div>
        </div>

        <!-- Logs -->
        <div class="card">
            <h3>LOGS RECIENTES</h3>
            <div id="log-area" class="logs">Cargando logs…</div>
        </div>
    </section>

    <!-- ===== CHANNELS ===== -->
    <section class="pane" id="channels">
        <div class="card" style="margin-bottom:12px">
            <div class="toolbar" style="margin-bottom:10px">
                <h3 style="margin:0">VISTA EN VIVO</h3>
                <span style="color:var(--muted); font-size:.8rem; margin-left:auto; font-family:'IBM Plex Mono',monospace">canales en análisis, refresco cada 3s</span>
            </div>
            <div class="grid g-4" id="live-grid"></div>
        </div>
        <div class="card">
            <div class="toolbar">
                <h3 style="margin:0">RESUMEN DE CANALES</h3>
                <input id="chan-search" class="search" placeholder="buscar canal…" oninput="renderChannels()">
                <span id="chan-count" style="color:var(--muted); font-size:.85rem; margin-left:auto; font-family:'IBM Plex Mono',monospace"></span>
                <button class="btn btn-danger" onclick="resetData()" style="padding:8px 14px">Borrar historial</button>
            </div>
            <p class="legend">
                <b>¿Qué significa «Alerta»?</b> Un canal se marca en alerta cuando incumple algún umbral configurado:
                <span class="lg-item">Zapping &gt; {{ env.MAX_ZAPPING_MS }} ms</span>
                <span class="lg-item">Volumen &lt; {{ env.MIN_LOUDNESS_LUFS }} LUFS</span>
                <span class="lg-item">Pantalla negra &gt; {{ 100 - env.BLACK_SCREEN_PERCENTAGE|float }}%</span>
                <span class="lg-item">Desync A/V &gt; ±{{ env.AV_SYNC_WARNING_MS }} ms</span>.
                El motivo exacto aparece bajo el estado de cada canal. Ajusta los umbrales en <b>Configuración</b>.
            </p>
            <div class="tbl-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>Canal</th><th>Última medición</th><th>Zapping</th>
                            <th>Volumen</th><th>P. Negra</th><th>Resolución</th><th>Sync A/V</th><th>Estado</th>
                        </tr>
                    </thead>
                    <tbody id="channels-tbody">
                        <tr><td colspan="7" style="text-align:center; color:var(--muted)">Cargando datos…</td></tr>
                    </tbody>
                </table>
            </div>
        </div>
    </section>

    <!-- ===== CONFIG ===== -->
    <section class="pane" id="config">
        <form id="config-form" class="grid g-2">
            <div class="card">
                <div class="section-title">Credenciales WIN TV</div>
                <div class="field"><label>Email</label><input type="text" name="WIN_EMAIL" value="{{ env.WIN_EMAIL }}"></div>
                <div class="field"><label>Password</label><input type="password" name="WIN_PASSWORD" value="{{ env.WIN_PASSWORD }}"></div>
                <div class="field"><label>Perfil</label><input type="text" name="WIN_PROFILE" value="{{ env.WIN_PROFILE }}"></div>

                <div class="section-title" style="margin-top:22px">Telegram (opcional)</div>
                <div class="field"><label>Bot Token</label><input type="text" name="TELEGRAM_BOT_TOKEN" value="{{ env.TELEGRAM_BOT_TOKEN }}"></div>
                <div class="field"><label>Chat ID</label><input type="text" name="TELEGRAM_CHAT_ID" value="{{ env.TELEGRAM_CHAT_ID }}"></div>
            </div>
            <div class="card">
                <div class="section-title">Umbrales de alerta</div>
                <div class="field"><label>Máx. Zapping (ms)</label><input type="number" name="MAX_ZAPPING_MS" value="{{ env.MAX_ZAPPING_MS }}"></div>
                <div class="field"><label>Mín. Loudness (LUFS)</label><input type="number" step="0.1" name="MIN_LOUDNESS_LUFS" value="{{ env.MIN_LOUDNESS_LUFS }}"></div>
                <div class="field"><label>Tolerancia Pantalla Negra (%)</label><input type="number" name="BLACK_SCREEN_PERCENTAGE" value="{{ env.BLACK_SCREEN_PERCENTAGE }}"></div>
                <div class="field"><label>Desync A/V warning (ms)</label><input type="number" name="AV_SYNC_WARNING_MS" value="{{ env.AV_SYNC_WARNING_MS }}"></div>
                <div class="field"><label>Desync A/V critico (ms)</label><input type="number" name="AV_SYNC_CRITICAL_MS" value="{{ env.AV_SYNC_CRITICAL_MS }}"></div>

                <div class="section-title" style="margin-top:22px">Monitoreo</div>
                <div class="field"><label>Canales en paralelo (pestañas de Edge · requiere reiniciar el monitor)</label><input type="number" min="1" max="8" name="PARALLEL_CHANNELS" value="{{ env.PARALLEL_CHANNELS }}"></div>
                <button type="button" onclick="saveConfig()" class="btn" style="width:100%; margin-top:18px">💾 Guardar cambios</button>
            </div>
        </form>
    </section>
</div>

<div id="toast" class="toast"></div>

<script>
    // ---- Tabs ----
    document.querySelectorAll('.tab').forEach(t => {
        t.addEventListener('click', () => {
            document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
            document.querySelectorAll('.pane').forEach(x => x.classList.remove('active'));
            t.classList.add('active');
            document.getElementById(t.dataset.pane).classList.add('active');
        });
    });

    let channelsData = [];

    // ---- Theme helper ----
    const css = (name) => getComputedStyle(document.body).getPropertyValue(name).trim();

    // ---- Charts ----
    Chart.defaults.font.family = "'IBM Plex Mono', monospace";
    let gridColor = css('--border');
    let tickColor = css('--muted');
    Chart.defaults.color = tickColor;

    const bufferChart = new Chart(document.getElementById('bufferChart'), {
        type: 'line',
        data: { labels: [], datasets: [{
            label: 'Zapping (ms)', data: [],
            borderColor: css('--brand'), backgroundColor: 'transparent',
            fill: false, tension: 0, pointRadius: 2, borderWidth: 2, stepped: false
        }]},
        options: {
            responsive: true, maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                x: { grid: { color: gridColor }, ticks: { maxTicksLimit: 8 } },
                y: { grid: { color: gridColor }, beginAtZero: true }
            }
        }
    });

    const healthChart = new Chart(document.getElementById('healthChart'), {
        type: 'doughnut',
        data: { labels: ['Operativos', 'Con alerta'], datasets: [{
            data: [0, 0], backgroundColor: [css('--green'), css('--red')], borderWidth: 0, hoverOffset: 4
        }]},
        options: { responsive: true, maintainAspectRatio: false, cutout: '68%', plugins: { legend: { position: 'bottom' } } }
    });

    // ---- Helpers ----
    function fmt(v, suffix='') { return (v === null || v === undefined || v === '') ? 'N/A' : v + suffix; }
    function showToast(msg, ok=true) {
        const t = document.getElementById('toast');
        t.textContent = msg;
        t.style.borderColor = ok ? 'var(--green)' : 'var(--red)';
        t.classList.add('show');
        setTimeout(() => t.classList.remove('show'), 2600);
    }

    // ---- Render channels table (with search) ----
    function renderChannels() {
        const tbody = document.getElementById('channels-tbody');
        const q = (document.getElementById('chan-search').value || '').toLowerCase();
        const filtered = channelsData.filter(ch => (ch.channel || '').toLowerCase().includes(q));
        document.getElementById('chan-count').textContent = filtered.length + ' canal(es)';
        if (!filtered.length) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--muted)">Sin resultados</td></tr>';
            return;
        }
        tbody.innerHTML = filtered.map(ch => {
            const res = ch.resolution_width ? (ch.resolution_width + '×' + ch.resolution_height) : 'N/A';
            const reasons = ch.alert_reasons || [];
            const reasonText = reasons.length ? reasons.join(' · ') : 'Dentro de umbrales';
            const badge = ch.is_error
                ? `<span class="badge err" title="${reasonText}">⚠ Alerta</span><div class="reason">${reasonText}</div>`
                : `<span class="badge ok" title="${reasonText}">● OK</span>`;
            const avSync = ch.av_drift_ms !== null && ch.av_drift_ms !== undefined
                ? (ch.av_drift_ms > 0 ? '+' : '') + ch.av_drift_ms + ' ms'
                : 'N/A';
            return `<tr class="${ch.is_error ? 'row-err' : ''}">
                <td><strong>${ch.channel}</strong></td>
                <td style="color:var(--muted)">${ch.timestamp || '—'}</td>
                <td>${fmt(ch.zapping_ms, ' ms')}</td>
                <td>${fmt(ch.loudness_lufs)}</td>
                <td>${fmt(ch.black_screen_percentage, '%')}</td>
                <td>${res}</td>
                <td>${avSync}</td>
                <td>${badge}</td>
            </tr>`;
        }).join('');
    }

    // ---- Live viewer (parallel slots) ----
    let liveSlots = {};
    let liveParallel = 4;
    let monitorRunning = false;
    // A slot whose last update is older than this is almost certainly wedged.
    const STALE_SECONDS = 90;

    function ageSeconds(ts) {
        if (!ts) return null;
        // status.json timestamps are local wall-clock, "YYYY-MM-DD HH:MM:SS".
        const d = new Date(ts.replace(' ', 'T'));
        if (isNaN(d)) return null;
        return Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
    }

    function renderLive() {
        const grid = document.getElementById('live-grid');
        const count = Math.max(liveParallel, Object.keys(liveSlots).length, 4);
        let html = '';
        for (let i = 0; i < count; i++) {
            const s = liveSlots[String(i)];
            if (!monitorRunning || !s || !s.channel) {
                html += `<div class="thumb-tile">
                    <div class="shot"><div class="empty">${monitorRunning ? 'Slot ' + (i + 1) + ' inactivo' : 'Monitor detenido'}</div></div>
                    <div class="cap"><b>—</b><span>${monitorRunning ? 'esperando canal' : 'pulsa «Iniciar monitoreo»'}</span></div>
                </div>`;
                continue;
            }
            const age = ageSeconds(s.updated);
            const stale = age !== null && age > STALE_SECONDS;
            const t = (s.updated || '').split(' ')[1] || '';
            // Only show the image when it actually belongs to the channel named
            // in the caption; otherwise the tile would mislabel the previous one.
            const matches = s.thumb_channel && s.thumb_channel === s.channel;
            let shot;
            if (stale) {
                shot = `<div class="empty warn">⚠ Sin actualizar hace ${age}s<br>Pulsa «Reiniciar análisis»</div>`;
            } else if (matches) {
                shot = `<div class="empty">Cargando imagen…</div>
                        <img src="/thumb/${i}?t=${Date.now()}" onerror="this.remove()">`;
            } else {
                shot = `<div class="empty">Sintonizando ${s.channel}…</div>`;
            }
            html += `<div class="thumb-tile${stale ? ' stale' : ' ok'}">
                <div class="shot">${shot}</div>
                <div class="cap"><b>${s.channel}</b><span title="${s.state || ''}">${stale ? 'trabado' : (s.state || '')} ${t}</span></div>
            </div>`;
        }
        grid.innerHTML = html;
    }
    setInterval(renderLive, 3000);
    renderLive();

    // ---- Main poll ----
    function updateDash() {
        fetch('/api/status').then(r => r.json()).then(data => {
            liveSlots = data.slots || {};
            liveParallel = data.parallel || 4;
            document.getElementById('hb').textContent = 'actualizado ' + (data.timestamp ? data.timestamp.split(' ')[1] : '');
            document.getElementById('val-channel').textContent = data.current_channel || 'N/A';
            document.getElementById('val-event').textContent = data.last_event || '—';
            document.getElementById('val-time').textContent = data.timestamp || '—';
            const m = data.last_metrics;
            if (m) {
                document.getElementById('val-zapping').textContent = fmt(m.zapping_ms);
                document.getElementById('val-loudness').textContent = fmt(m.loudness_lufs);
                document.getElementById('val-black').textContent = fmt(m.black_screen_percentage);
                document.getElementById('val-res').textContent = m.resolution_width ? (m.resolution_width + '×' + m.resolution_height) : 'N/A';
                document.getElementById('val-avsync').textContent = (m.av_drift_ms !== null && m.av_drift_ms !== undefined) ? (m.av_drift_ms > 0 ? '+' : '') + m.av_drift_ms : 'N/A';
            }
        }).catch(() => { document.getElementById('hb').textContent = 'sin conexión'; });

        fetch('/api/logs').then(r => r.json()).then(data => {
            const el = document.getElementById('log-area');
            el.textContent = data.logs;
            el.scrollTop = el.scrollHeight;
        });

        fetch('/api/channels').then(r => r.json()).then(data => {
            if (data.error) return;
            channelsData = data;
            const total = data.length;
            const errs = data.filter(c => c.is_error).length;
            const zappings = data.map(c => c.zapping_ms).filter(v => typeof v === 'number');
            const avg = zappings.length ? Math.round(zappings.reduce((a,b)=>a+b,0)/zappings.length) : '—';
            document.getElementById('k-total').textContent = total;
            document.getElementById('k-ok').textContent = total - errs;
            document.getElementById('k-err').textContent = errs;
            document.getElementById('k-zapping').textContent = avg;
            healthChart.data.datasets[0].data = [total - errs, errs];
            healthChart.update('none');
            renderChannels();
        });

        fetch('/api/history?limit=40').then(r => r.json()).then(rows => {
            if (!Array.isArray(rows)) return;
            bufferChart.data.labels = rows.map(r => (r.timestamp || '').split(' ')[1] || '');
            bufferChart.data.datasets[0].data = rows.map(r => r.zapping_ms);
            bufferChart.update('none');
        });
    }

    // ---- Control center ----
    function postCtl(url) {
        return fetch(url, { method: 'POST' }).then(r => r.json());
    }
    function ctlBrowser() {
        const b = document.getElementById('btn-browser');
        const label = b.textContent;
        b.disabled = true; b.textContent = '⏳ Abriendo Edge…';
        postCtl('/api/browser/open')
            .then(r => showToast(r.message, r.ok))
            .catch(() => showToast('No se pudo contactar al dashboard', false))
            .finally(() => { b.disabled = false; b.textContent = label; refreshControl(); });
    }
    function ctlBrowserClose() {
        if (!confirm('Cerrar el navegador de monitoreo? Se detiene el monitor y se cierran las ventanas de Edge del perfil de monitoreo. Tu Edge personal NO se toca. Tendras que volver a iniciar sesion en WIN.')) return;
        postCtl('/api/browser/close').then(r => { showToast(r.message, r.ok); liveSlots = {}; renderLive(); refreshControl(); });
    }
    function ctlStart()   { postCtl('/api/monitor/start').then(r => { showToast(r.message, r.ok !== false); refreshControl(); }); }
    function ctlStop()    { postCtl('/api/monitor/stop').then(r => { showToast(r.message, r.ok); liveSlots = {}; renderLive(); refreshControl(); }); }
    function ctlRestart() {
        const btn = document.getElementById('btn-restart');
        btn.disabled = true; btn.textContent = '🔄 Reiniciando…';
        liveSlots = {}; renderLive();
        postCtl('/api/monitor/restart').then(r => {
            showToast(r.message, r.ok);
        }).catch(() => showToast('Error al reiniciar', false)).finally(() => {
            btn.textContent = '🔄 Reiniciar análisis';
            refreshControl();
        });
    }

    function refreshControl() {
        fetch('/api/control').then(r => r.json()).then(s => {
            monitorRunning = s.monitor_running;
            const b = document.getElementById('st-browser');
            const m = document.getElementById('st-monitor');
            b.textContent = 'Navegador: ' + (s.browser_up ? 'Abierto' + (s.tabs ? ' (' + s.tabs + ' pestañas)' : '') : 'Cerrado');
            b.className = 'badge ' + (s.browser_up ? 'ok' : 'err');
            m.textContent = 'Monitor: ' + (s.monitor_running ? 'Corriendo' : 'Detenido');
            m.className = 'badge ' + (s.monitor_running ? 'ok' : 'err');
            // Never disable this one: when Edge is already up it re-opens and
            // raises the WIN tab, which is the way out of a hidden/orphan window.
            const bb = document.getElementById('btn-browser');
            bb.disabled = false;
            bb.textContent = s.browser_up ? '① Ir a la ventana de WIN' : '① Abrir navegador e iniciar sesión';
            document.getElementById('btn-start').disabled = !s.browser_up || s.monitor_running;
            document.getElementById('btn-restart').disabled = !s.browser_up;
            document.getElementById('btn-stop').disabled = !s.monitor_running;
            document.getElementById('btn-browser-close').disabled = !s.browser_up;
        }).catch(() => {});
    }

    function resetData() {
        if (!confirm('¿Borrar TODO el historial de mediciones? Esta acción no se puede deshacer.')) return;
        fetch('/api/reset', { method: 'POST' }).then(r => r.json()).then(res => {
            showToast(res.message, res.ok);
            updateDash();
        }).catch(() => showToast('Error al borrar', false));
    }

    function saveConfig() {
        const fd = new FormData(document.getElementById('config-form'));
        const data = {}; fd.forEach((v, k) => data[k] = v);
        fetch('/api/config', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data)
        }).then(r => r.json()).then(res => showToast(res.message || 'Guardado'))
          .catch(() => showToast('Error al guardar', false));
    }

    // ---- Day / night theme ----
    const rootEl = document.documentElement;
    const toggleBtn = document.getElementById('theme-toggle');
    function updateChartTheme() {
        const grid = css('--border');
        const tick = css('--muted');
        Chart.defaults.color = tick;
        [bufferChart, healthChart].forEach(ch => {
            if (ch.options.scales) {
                Object.values(ch.options.scales).forEach(s => {
                    if (s.grid) s.grid.color = grid;
                    if (s.ticks) s.ticks.color = tick;
                });
            }
            if (ch.options.plugins && ch.options.plugins.legend)
                ch.options.plugins.legend.labels = { color: tick };
            ch.update('none');
        });
    }
    function applyTheme(t) {
        rootEl.setAttribute('data-theme', t);
        localStorage.setItem('wintv-theme', t);
        toggleBtn.textContent = t === 'dark' ? '☀️' : '🌙';
        updateChartTheme();
    }
    toggleBtn.addEventListener('click', () => {
        applyTheme(rootEl.getAttribute('data-theme') === 'light' ? 'dark' : 'light');
    });
    applyTheme(localStorage.getItem('wintv-theme') || 'dark');

    setInterval(updateDash, 2000);
    setInterval(refreshControl, 2500);
    updateDash();
    refreshControl();
</script>
</body>
</html>
"""

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE, env=load_env())

@app.route('/api/status')
def get_status():
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, 'r') as f:
                return jsonify(json.load(f))
        except:
            pass
    return jsonify({"current_channel": "Monitor no iniciado", "last_event": "Aún no hay datos"})

@app.route('/api/logs')
def get_logs():
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, 'r') as f:
                lines = f.readlines()
                return jsonify({"logs": "".join(lines[-20:])})
        except:
            pass
    return jsonify({"logs": "Archivo de log no encontrado."})

@app.route('/api/config', methods=['POST'])
def update_config():
    # Merge over the existing .env instead of overwriting it, so keys that are
    # not part of the form (BROWSER_ENGINE, FFMPEG_BINARY, ...) survive a save.
    env = load_env()
    env.update(request.json or {})
    save_env(env)
    # Apply immediately in this process; the monitor re-reads .env between batches.
    config.refresh_thresholds()
    return jsonify({"message": "Configuración guardada y aplicada. El monitor la toma en su próximo lote de canales."})


@app.route('/thumb/<int:slot>')
def get_thumb(slot):
    """Latest live screenshot for a monitor slot (dashboard channel viewer)."""
    path = os.path.join(THUMBS_DIR, f'slot_{slot}.png')
    if not os.path.exists(path):
        abort(404)
    resp = send_file(path, mimetype='image/png', conditional=False)
    resp.headers['Cache-Control'] = 'no-store'
    return resp

@app.route('/api/control')
def control_status():
    up = is_browser_up()
    return jsonify({
        'browser_up': up,
        'monitor_running': is_monitor_running(),
        'tabs': len(_cdp_pages()) if up else 0,
    })


def _monitor_edge_pids():
    """
    PIDs of the monitoring Edge only, matched by --user-data-dir=edge_profile.
    The user's personal Edge uses another profile and is never included.
    """
    if not sys.platform.startswith('win'):
        return []
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -like '*" + os.path.basename(EDGE_PROFILE) + "*' } | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', ps],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return [int(x) for x in out.stdout.split() if x.strip().isdigit()]
    except Exception:
        return []


def _visible_window_pids():
    """PIDs owning at least one visible, titled top-level Edge/Chromium window."""
    if not sys.platform.startswith('win'):
        return set()
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    pids = set()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if cls.value == 'Chrome_WidgetWin_1':
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
        return True

    user32.EnumWindows(_cb, 0)
    return pids


def _monitor_edge_has_window():
    return bool(set(_monitor_edge_pids()) & _visible_window_pids())


def _kill_monitor_edge():
    pids = _monitor_edge_pids()
    for pid in pids:
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/F', '/T'], capture_output=True)
        except Exception:
            pass
    return len(pids)


def _launch_edge_visible(args):
    """
    Start Edge with a guaranteed visible window, detached from the dashboard.

    If the dashboard itself was started from a hidden console (background
    PowerShell, scheduled task, IDE runner), Windows passes that SW_HIDE show
    state down through STARTUPINFO and Edge opens its first window hidden: the
    process and CDP port are up, but the user sees nothing. Forcing
    SW_SHOWNORMAL fixes that. DETACHED_PROCESS drops the inherited console;
    note it does NOT change the parent PID, so killing the dashboard with
    taskkill /T still takes this Edge down with it.
    """
    kwargs = {}
    if sys.platform.startswith('win'):
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1  # SW_SHOWNORMAL
        kwargs['startupinfo'] = si
        kwargs['creationflags'] = (subprocess.DETACHED_PROCESS
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
        kwargs['close_fds'] = True
    subprocess.Popen(args, **kwargs)


def _wait_for(predicate, timeout=10.0, step=0.5):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


@app.route('/api/browser/open', methods=['POST'])
def browser_open():
    """
    Give the user a visible WIN window to log into.

    Three cases:
      - No monitoring Edge running: launch it (visible, with the CDP port).
      - Running WITH a visible window: hand it the URL; Chromium opens the tab
        in the existing instance and raises its window.
      - Running WITHOUT any visible window (started hidden, see
        _launch_edge_visible): it can't be recovered in place, so it is closed
        and relaunched visibly. The session survives: it lives in the profile's
        cookies, not in the process.
    """
    edge = find_edge()
    if not edge:
        return jsonify({'ok': False, 'message': 'No se encontró Microsoft Edge en el sistema.'}), 500

    relaunched = False
    if is_browser_up():
        if _monitor_edge_has_window():
            try:
                _launch_edge_visible([edge, f'--user-data-dir={EDGE_PROFILE}', WIN_URL])
            except Exception as e:
                return jsonify({'ok': False, 'message': f'No se pudo enfocar el navegador: {e}'}), 500
            return jsonify({'ok': True, 'message': (
                'El navegador de monitoreo ya estaba abierto: se abrió una pestaña de WIN y se trajo al frente.')})
        # Alive but invisible: restart it.
        _stop_monitor()
        _kill_monitor_edge()
        _wait_for(lambda: not is_browser_up(), timeout=8)
        relaunched = True

    args = [
        edge,
        f'--remote-debugging-port={EDGE_DEBUG_PORT}',
        f'--user-data-dir={EDGE_PROFILE}',
        '--no-first-run',
        '--no-default-browser-check',
        '--new-window',
        WIN_URL,
    ]
    try:
        _launch_edge_visible(args)
    except Exception as e:
        return jsonify({'ok': False, 'message': f'No se pudo abrir Edge: {e}'}), 500

    if not _wait_for(is_browser_up, timeout=12):
        return jsonify({'ok': False, 'message': (
            'Edge se lanzó pero no respondió en el puerto de control. '
            'Pulsa "Cerrar navegador" y vuelve a intentarlo.')}), 500

    visible = _wait_for(_monitor_edge_has_window, timeout=6) if sys.platform.startswith('win') else True
    prefix = 'Había un Edge de monitoreo abierto sin ventana; se reinició. ' if relaunched else ''
    if not visible:
        return jsonify({'ok': False, 'message': prefix + (
            'Edge arrancó pero Windows no muestra su ventana. Revisa la barra de tareas; '
            'si no aparece, pulsa "Cerrar navegador" y vuelve a intentarlo.')}), 500
    return jsonify({'ok': True, 'message': prefix + (
        'Edge abierto. Inicia sesión en WIN, elige tu perfil y luego pulsa "Iniciar monitoreo".')})


@app.route('/api/browser/close', methods=['POST'])
def browser_close():
    """
    Close ONLY the monitoring Edge, for when it is wedged and reopening is the
    only way out. Matching is by --user-data-dir (see _monitor_edge_pids), so
    the user's personal Edge is never touched.
    """
    _stop_monitor()
    _clear_thumbs()

    if not sys.platform.startswith('win'):
        return jsonify({'ok': False, 'message': 'Cierre automático solo implementado en Windows.'}), 501

    n = _kill_monitor_edge()
    if not n:
        return jsonify({'ok': True, 'message': 'No había un navegador de monitoreo abierto.'})
    return jsonify({'ok': True, 'message': (
        f'Navegador de monitoreo cerrado ({n} proceso(s)). '
        'Tu Edge personal no se tocó. Pulsa "Abrir navegador" para empezar de nuevo.')})


@app.route('/api/monitor/start', methods=['POST'])
def monitor_start():
    if is_monitor_running():
        return jsonify({'ok': True, 'message': 'El monitor ya está corriendo.'})
    if not is_browser_up():
        return jsonify({'ok': False, 'message': 'Primero abre el navegador e inicia sesión en WIN.'}), 400
    ok, msg = _start_monitor()
    if not ok:
        return jsonify({'ok': False, 'message': msg}), 500
    return jsonify({'ok': True, 'message': 'Monitor iniciado. El escaneo comenzará en unos segundos.'})


@app.route('/api/monitor/stop', methods=['POST'])
def monitor_stop():
    _stop_monitor()
    _clear_thumbs()
    return jsonify({'ok': True, 'message': 'Monitor detenido.'})


@app.route('/api/monitor/restart', methods=['POST'])
def monitor_restart():
    """
    Full reset of the analysis: kill the monitor, close the stuck player tabs,
    wipe the live thumbnails, and start over. For when a slot freezes on a dead
    stream and the normal stop/start no longer clears it.
    """
    if not is_browser_up():
        return jsonify({'ok': False,
                        'message': 'El navegador no está abierto. Pulsa "Abrir navegador" e inicia sesión.'}), 400
    _stop_monitor()
    closed = _close_extra_tabs()
    _clear_thumbs()
    ok, msg = _start_monitor()
    if not ok:
        return jsonify({'ok': False, 'message': msg}), 500
    return jsonify({
        'ok': True,
        'message': f'Análisis reiniciado. {closed} pestaña(s) cerrada(s), miniaturas limpiadas, monitor arrancado.'
    })


@app.route('/api/history')
def get_history():
    """Returns the last N measurements (oldest -> newest) for trend charts."""
    try:
        limit = int(request.args.get('limit', 40))
    except (TypeError, ValueError):
        limit = 40

    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT timestamp, channel, zapping_ms, black_screen_percentage,
                   loudness_lufs, resolution_width, resolution_height, av_drift_ms
            FROM metrics
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        rows.reverse()  # chronological order for the chart
        return jsonify(rows)
    except Exception as e:
        return jsonify({"error": str(e)})


@app.route('/api/channels')
def get_channels_summary():
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        
        # Query latest metric for each channel
        query = """
            SELECT m.*
            FROM metrics m
            INNER JOIN (
                SELECT channel, MAX(timestamp) as max_ts
                FROM metrics
                GROUP BY channel
            ) latest ON m.channel = latest.channel AND m.timestamp = latest.max_ts
            ORDER BY m.channel ASC
        """
        cursor.execute(query)
        rows = cursor.fetchall()
        conn.close()
        
        # Re-read .env so threshold changes saved in the Config tab apply to
        # this evaluation immediately, without restarting the dashboard.
        config.refresh_thresholds()
        black_limit = 100 - config.BLACK_SCREEN_PERCENTAGE
        summary = []
        for r in rows:
            d = dict(r)
            # Build human-readable reasons for any threshold breach.
            # 'is not None' so a legitimate 0.0 still gets evaluated.
            reasons = []
            if d['zapping_ms'] is not None and d['zapping_ms'] > config.MAX_ZAPPING_MS:
                reasons.append(f"Zapping {round(d['zapping_ms'])} ms supera el umbral de {config.MAX_ZAPPING_MS} ms")
            if d['loudness_lufs'] is not None and d['loudness_lufs'] < config.MIN_LOUDNESS_LUFS:
                reasons.append(f"Volumen {d['loudness_lufs']} LUFS por debajo del mínimo {config.MIN_LOUDNESS_LUFS} LUFS")
            if d['black_screen_percentage'] is not None and d['black_screen_percentage'] > black_limit:
                reasons.append(f"Pantalla negra {d['black_screen_percentage']}% supera el límite de {round(black_limit, 1)}%")
            av_drift = d.get('av_drift_ms')
            if av_drift is not None and abs(av_drift) > config.AV_SYNC_WARNING_MS:
                reasons.append(f"Desincronización audio/video {av_drift:+.0f} ms (umbral ±{config.AV_SYNC_WARNING_MS:.0f} ms)")

            d['is_error'] = bool(reasons)
            d['alert_reasons'] = reasons
            summary.append(d)

        return jsonify(summary)
    except Exception as e:
        return jsonify({"error": str(e)})


@app.route('/api/reset', methods=['POST'])
def reset_metrics():
    """Wipe all stored measurements (used by the 'Borrar historial' button)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        n = conn.execute("DELETE FROM metrics").rowcount
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'message': f'Historial borrado ({n} registros eliminados).'})
    except Exception as e:
        return jsonify({'ok': False, 'message': str(e)}), 500

if __name__ == '__main__':
    print("Dashboard iniciado en http://localhost:5002")
    # threaded=True so the dashboard's frequent polling requests don't queue up.
    app.run(host='0.0.0.0', port=5002, threaded=True)
