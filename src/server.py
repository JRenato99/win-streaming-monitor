from flask import Flask, render_template_string, jsonify, request
import os
import sys
import json
import shutil
import signal
import sqlite3
import subprocess
import urllib.request
from config import PROJECT_ROOT, DB_PATH, MAX_BUFFER_MS, MIN_LOUDNESS_LUFS, BLACK_SCREEN_PERCENTAGE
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


def load_env():
    env_vars = {}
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

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="utf-8">
    <title>WIN TV Monitor · QoE 24/7</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
    <style>
        :root, [data-theme="dark"] {
            --bg: #07070a;
            --bg-2: #0f0f14;
            --card: #131318;
            --card-2: #1b1b22;
            --border: #29292f;
            --text: #f4f4f7;
            --muted: #9094a1;
            --brand: #ff6b00;
            --brand-2: #ff2d55;
            --cyan: #22d3ee;
            --green: #34d399;
            --red: #f87171;
            --amber: #fbbf24;
            --glow: rgba(255,107,0,.16);
            --glow-2: rgba(255,45,85,.10);
            --shadow: 0 10px 30px rgba(0,0,0,.45);
            --radius: 16px;
        }
        [data-theme="light"] {
            --bg: #f4f5f8;
            --bg-2: #ffffff;
            --card: #ffffff;
            --card-2: #f6f7fa;
            --border: #e5e7ee;
            --text: #16181f;
            --muted: #616979;
            --brand: #ff5a00;
            --brand-2: #ff2d55;
            --cyan: #0891b2;
            --green: #059669;
            --red: #dc2626;
            --amber: #d97706;
            --glow: rgba(255,107,0,.10);
            --glow-2: rgba(255,45,85,.06);
            --shadow: 0 10px 30px rgba(20,20,45,.10);
        }
        * { box-sizing: border-box; }
        body {
            margin: 0;
            background:
                radial-gradient(1200px 600px at 100% -10%, var(--glow), transparent 60%),
                radial-gradient(900px 500px at -10% 0%, var(--glow-2), transparent 55%),
                var(--bg);
            color: var(--text);
            font-family: 'Inter', -apple-system, 'Segoe UI', sans-serif;
            min-height: 100vh;
            -webkit-font-smoothing: antialiased;
            transition: background .35s ease, color .35s ease;
        }
        .wrap { max-width: 1640px; margin: 0 auto; padding: 14px 24px 24px; }

        /* Header */
        header {
            display: flex; align-items: center; justify-content: space-between;
            gap: 16px; flex-wrap: wrap; margin-bottom: 12px;
        }
        .brand { display: flex; align-items: center; gap: 14px; }
        .logo {
            width: 48px; height: 48px; border-radius: 13px;
            background: linear-gradient(135deg, var(--brand), var(--brand-2));
            display: grid; place-items: center; font-weight: 800; font-size: 20px; color: #fff;
            box-shadow: 0 8px 24px rgba(255,45,85,.35);
        }
        .brand h1 { margin: 0; font-size: 1.35rem; font-weight: 800; letter-spacing: -.02em; }
        .brand p { margin: 2px 0 0; font-size: .82rem; color: var(--muted); }
        .live {
            display: inline-flex; align-items: center; gap: 8px;
            background: rgba(52,211,153,.12); color: var(--green);
            border: 1px solid rgba(52,211,153,.3);
            padding: 8px 14px; border-radius: 999px; font-size: .82rem; font-weight: 600;
        }
        .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--green); position: relative; }
        .dot::after {
            content:''; position:absolute; inset:-4px; border-radius:50%;
            background: var(--green); opacity:.5; animation: pulse 1.6s infinite;
        }
        @keyframes pulse { 0%{transform:scale(.6);opacity:.6} 100%{transform:scale(2.2);opacity:0} }
        .header-right { display: flex; align-items: center; gap: 12px; }
        .theme-btn {
            width: 42px; height: 42px; border-radius: 12px; cursor: pointer;
            background: var(--card); border: 1px solid var(--border); color: var(--text);
            font-size: 18px; display: grid; place-items: center; transition: .2s; font-family: inherit;
        }
        .theme-btn:hover { border-color: var(--brand); transform: translateY(-1px); }

        /* Tabs */
        .tabs { display: flex; gap: 6px; margin-bottom: 12px; background: var(--card); padding: 5px; border-radius: 12px; border: 1px solid var(--border); width: fit-content; }
        .tab {
            border: none; background: transparent; color: var(--muted);
            padding: 10px 18px; border-radius: 10px; cursor: pointer; font-size: .9rem;
            font-weight: 600; font-family: inherit; transition: .2s;
        }
        .tab:hover { color: var(--text); }
        .tab.active { background: linear-gradient(135deg, var(--brand), var(--brand-2)); color: #fff; box-shadow: 0 6px 18px rgba(255,107,0,.3); }
        .pane { display: none; animation: fade .35s ease; }
        .pane.active { display: block; }
        @keyframes fade { from{opacity:0; transform:translateY(6px)} to{opacity:1; transform:none} }

        /* Cards & grid */
        .grid { display: grid; gap: 12px; }
        .g-4 { grid-template-columns: repeat(4, 1fr); }
        .g-3 { grid-template-columns: repeat(3, 1fr); }
        .g-2 { grid-template-columns: 1.6fr 1fr; }
        @media (max-width: 980px){ .g-4{grid-template-columns:repeat(2,1fr)} .g-3{grid-template-columns:1fr} .g-2{grid-template-columns:1fr} }
        @media (max-width: 560px){ .g-4{grid-template-columns:1fr} }
        .card {
            background: var(--card);
            border: 1px solid var(--border); border-radius: var(--radius);
            padding: 13px 16px; position: relative; overflow: hidden;
            box-shadow: var(--shadow);
            transition: background .35s ease, border-color .35s ease;
        }
        .card h3 { margin: 0 0 10px; font-size: .9rem; font-weight: 700; display:flex; align-items:center; gap:8px; }

        /* KPI cards */
        .card.kpi { padding: 10px 14px; }
        .kpi { display: flex; flex-direction: column; gap: 2px; }
        .kpi .ico { width: 26px; height: 26px; border-radius: 8px; display: grid; place-items: center; font-size: 13px; margin-bottom: 2px; }
        .kpi .label { color: var(--muted); font-size: .7rem; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
        .kpi .value { font-size: 1.35rem; font-weight: 800; letter-spacing: -.02em; line-height: 1.1; }
        .kpi .unit { color: var(--muted); font-size: .8rem; font-weight: 600; }
        .tint-orange .ico{ background:rgba(255,107,0,.15); color:var(--brand);}
        .tint-cyan .ico{ background:rgba(34,211,238,.15); color:var(--cyan);}
        .tint-green .ico{ background:rgba(52,211,153,.15); color:var(--green);}
        .tint-amber .ico{ background:rgba(251,191,36,.15); color:var(--amber);}
        .tint-red .ico{ background:rgba(248,113,113,.15); color:var(--red);}

        /* Live status strip */
        .status-strip { display: grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 14px; margin-bottom: 10px; }
        @media (max-width:760px){ .status-strip{grid-template-columns:1fr} }
        .status-strip .label { color: var(--muted); font-size: .72rem; text-transform: uppercase; letter-spacing: .05em; font-weight: 600; }
        .status-strip .big { font-size: 1.05rem; font-weight: 700; margin-top: 3px; }
        .chan-name { color: var(--brand); }

        .badge { padding: 4px 11px; border-radius: 999px; font-size: .76rem; font-weight: 700; display:inline-flex; align-items:center; gap:6px;}
        .badge.ok { background: rgba(52,211,153,.14); color: var(--green); border:1px solid rgba(52,211,153,.3);}
        .badge.err { background: rgba(248,113,113,.14); color: var(--red); border:1px solid rgba(248,113,113,.3);}

        canvas { max-width: 100%; }
        .chart-box { position: relative; height: 142px; }

        /* Logs */
        .logs {
            background: #070b12; border: 1px solid var(--border); border-radius: 12px;
            padding: 12px 14px; height: 150px; overflow-y: auto;
            font-family: 'JetBrains Mono', monospace; font-size: .78rem; line-height: 1.5;
            color: #9fe8c0; white-space: pre-wrap; word-break: break-word;
        }
        .logs::-webkit-scrollbar{width:8px} .logs::-webkit-scrollbar-thumb{background:var(--border); border-radius:8px}

        /* Table */
        .tbl-wrap { overflow-x: auto; border-radius: 12px; border: 1px solid var(--border); }
        table { width: 100%; border-collapse: collapse; font-size: .88rem; }
        thead th {
            background: var(--card-2); color: var(--muted); text-align: left;
            padding: 13px 16px; font-weight: 700; font-size: .76rem; text-transform: uppercase; letter-spacing: .04em;
            position: sticky; top: 0;
        }
        tbody td { padding: 12px 16px; border-top: 1px solid var(--border); }
        tbody tr { transition: background .15s; }
        tbody tr:hover { background: rgba(255,255,255,.025); }
        tbody tr.row-err { background: rgba(248,113,113,.06); }
        .toolbar { display:flex; gap:10px; align-items:center; margin-bottom:14px; flex-wrap:wrap;}
        .search {
            background: var(--bg-2); border: 1px solid var(--border); color: var(--text);
            padding: 10px 14px; border-radius: 10px; font-family: inherit; font-size: .88rem; min-width: 240px; outline: none;
        }
        .search:focus { border-color: var(--brand); }

        /* Forms */
        .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
        @media (max-width:760px){ .form-grid{grid-template-columns:1fr} }
        .field { margin-bottom: 14px; }
        .field label { display:block; color: var(--muted); font-size: .8rem; font-weight: 600; margin-bottom: 6px; }
        .field input {
            width: 100%; background: var(--bg-2); border: 1px solid var(--border); color: var(--text);
            padding: 11px 13px; border-radius: 10px; font-family: inherit; font-size: .9rem; outline: none; transition:.2s;
        }
        .field input:focus { border-color: var(--brand); box-shadow: 0 0 0 3px rgba(255,107,0,.12); }
        .btn {
            background: linear-gradient(135deg, var(--brand), var(--brand-2)); color:#fff; border:none;
            padding: 10px 16px; border-radius: 10px; font-weight: 700; font-size:.85rem; cursor:pointer;
            font-family: inherit; transition: .2s; box-shadow: 0 8px 22px rgba(255,107,0,.28);
        }
        .btn:hover { transform: translateY(-1px); filter:brightness(1.05); }
        .btn:disabled { opacity:.4; cursor:not-allowed; filter:grayscale(.4); transform:none; box-shadow:none; }
        .btn-2 { background: linear-gradient(135deg, var(--cyan), #0e7490); box-shadow: 0 8px 22px rgba(34,211,238,.25); }
        .btn-danger { background: linear-gradient(135deg, var(--red), #b91c1c); box-shadow: 0 8px 22px rgba(248,113,113,.25); }
        .control-row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
        .ctl-status { display:flex; gap:8px; margin-left:auto; flex-wrap:wrap; }
        .ctl-hint { color:var(--muted); font-size:.8rem; margin:10px 0 0; line-height:1.5; }
        .ctl-hint b { color: var(--text); }
        .reason { color: var(--amber); font-size: .72rem; margin-top: 5px; line-height: 1.35; max-width: 260px; }
        .legend { color: var(--muted); font-size: .8rem; line-height: 1.5; margin: 0 0 12px; }
        .legend b { color: var(--text); }
        .lg-item { display:inline-block; background: var(--bg-2); border:1px solid var(--border); border-radius:7px; padding:2px 8px; margin:0 3px; font-weight:600; color:var(--text); }
        .section-title { color: var(--brand); font-size:.82rem; font-weight:700; text-transform:uppercase; letter-spacing:.06em; margin: 4px 0 14px; }
        .toast {
            position: fixed; bottom: 24px; right: 24px; background: var(--card); border:1px solid var(--green);
            color: var(--text); padding: 14px 20px; border-radius: 12px; box-shadow: 0 10px 30px rgba(0,0,0,.4);
            transform: translateY(20px); opacity:0; transition:.3s; z-index:50;
        }
        .toast.show { transform:none; opacity:1; }
    </style>
</head>
<body>
<div class="wrap">
    <header>
        <div class="brand">
            <div class="logo">W</div>
            <div>
                <h1>WIN TV Monitor</h1>
                <p>Monitoreo Sintético de Calidad · QoE/QoS 24/7</p>
            </div>
        </div>
        <div class="header-right">
            <div class="live"><span class="dot"></span> En vivo · <span id="hb">conectando…</span></div>
            <button id="theme-toggle" class="theme-btn" aria-label="Cambiar modo día/noche" title="Modo día / noche">🌙</button>
        </div>
    </header>

    <div class="tabs">
        <button class="tab active" data-pane="dash">📊 Dashboard</button>
        <button class="tab" data-pane="channels">📺 Canales</button>
        <button class="tab" data-pane="config">⚙️ Configuración</button>
    </div>

    <!-- ===== DASHBOARD ===== -->
    <section class="pane active" id="dash">
        <!-- Control center -->
        <div class="card" style="margin-bottom:12px">
            <h3>🎛️ Centro de control</h3>
            <div class="control-row">
                <button class="btn" id="btn-browser" onclick="ctlBrowser()">① Abrir navegador e iniciar sesión</button>
                <button class="btn btn-2" id="btn-start" onclick="ctlStart()">② Iniciar monitoreo</button>
                <button class="btn btn-danger" id="btn-stop" onclick="ctlStop()">■ Detener</button>
                <div class="ctl-status">
                    <span class="badge" id="st-browser">Navegador: —</span>
                    <span class="badge" id="st-monitor">Monitor: —</span>
                </div>
            </div>
            <p class="ctl-hint" id="ctl-hint">
                <b>1.</b> Abre el navegador, inicia sesión en WIN y elige tu perfil. <b>2.</b> Pulsa «Iniciar monitoreo» (deja la ventana de Edge abierta).
            </p>
        </div>

        <!-- KPIs -->
        <div class="grid g-4" style="margin-bottom:12px">
            <div class="card kpi tint-cyan">
                <div class="ico">📡</div>
                <div class="label">Canales monitoreados</div>
                <div class="value" id="k-total">—</div>
            </div>
            <div class="card kpi tint-green">
                <div class="ico">✅</div>
                <div class="label">Operativos</div>
                <div class="value" id="k-ok">—</div>
            </div>
            <div class="card kpi tint-red">
                <div class="ico">⚠️</div>
                <div class="label">Con alerta</div>
                <div class="value" id="k-err">—</div>
            </div>
            <div class="card kpi tint-orange">
                <div class="ico">⚡</div>
                <div class="label">Zapping promedio</div>
                <div class="value"><span id="k-buffer">—</span> <span class="unit">ms</span></div>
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
            <div class="grid g-4" style="margin-top:6px">
                <div class="card kpi tint-orange" style="background:var(--bg-2)">
                    <div class="label">Zapping</div><div class="value" style="font-size:1.15rem"><span id="val-buffer">N/A</span> <span class="unit">ms</span></div>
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
            </div>
        </div>

        <!-- Charts -->
        <div class="grid g-2" style="margin-bottom:12px">
            <div class="card">
                <h3>⚡ Tiempo de Zapping (recientes)</h3>
                <div class="chart-box"><canvas id="bufferChart"></canvas></div>
            </div>
            <div class="card">
                <h3>🩺 Salud de la red</h3>
                <div class="chart-box"><canvas id="healthChart"></canvas></div>
            </div>
        </div>

        <!-- Logs -->
        <div class="card">
            <h3>📜 Logs recientes</h3>
            <div id="log-area" class="logs">Cargando logs…</div>
        </div>
    </section>

    <!-- ===== CHANNELS ===== -->
    <section class="pane" id="channels">
        <div class="card">
            <div class="toolbar">
                <h3 style="margin:0">📺 Resumen de canales</h3>
                <input id="chan-search" class="search" placeholder="🔍 Buscar canal…" oninput="renderChannels()">
                <span id="chan-count" style="color:var(--muted); font-size:.85rem; margin-left:auto"></span>
                <button class="btn btn-danger" onclick="resetData()" style="padding:8px 14px">🗑️ Borrar historial</button>
            </div>
            <p class="legend">
                <b>¿Qué significa «Alerta»?</b> Un canal se marca en alerta cuando incumple algún umbral configurado:
                <span class="lg-item">Zapping &gt; {{ env.MAX_BUFFER_MS }} ms</span>
                <span class="lg-item">Volumen &lt; {{ env.MIN_LOUDNESS_LUFS }} LUFS</span>
                <span class="lg-item">Pantalla negra &gt; {{ 100 - env.BLACK_SCREEN_PERCENTAGE|float }}%</span>.
                El motivo exacto aparece bajo el estado de cada canal. Ajusta los umbrales en <b>Configuración</b>.
            </p>
            <div class="tbl-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>Canal</th><th>Última medición</th><th>Buffer</th>
                            <th>Volumen</th><th>P. Negra</th><th>Resolución</th><th>Estado</th>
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
                <div class="field"><label>Máx. Buffer (ms)</label><input type="number" name="MAX_BUFFER_MS" value="{{ env.MAX_BUFFER_MS }}"></div>
                <div class="field"><label>Mín. Loudness (LUFS)</label><input type="number" step="0.1" name="MIN_LOUDNESS_LUFS" value="{{ env.MIN_LOUDNESS_LUFS }}"></div>
                <div class="field"><label>Tolerancia Pantalla Negra (%)</label><input type="number" name="BLACK_SCREEN_PERCENTAGE" value="{{ env.BLACK_SCREEN_PERCENTAGE }}"></div>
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
    Chart.defaults.font.family = "'Inter', sans-serif";
    let gridColor = css('--border');
    let tickColor = css('--muted');
    Chart.defaults.color = tickColor;

    const bufferChart = new Chart(document.getElementById('bufferChart'), {
        type: 'line',
        data: { labels: [], datasets: [{
            label: 'Zapping (ms)', data: [],
            borderColor: '#ff6b00', backgroundColor: 'rgba(255,107,0,.15)',
            fill: true, tension: .35, pointRadius: 2, borderWidth: 2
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
            data: [0, 0], backgroundColor: ['#34d399', '#f87171'], borderWidth: 0, hoverOffset: 6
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
            tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; color:var(--muted)">Sin resultados</td></tr>';
            return;
        }
        tbody.innerHTML = filtered.map(ch => {
            const res = ch.resolution_width ? (ch.resolution_width + '×' + ch.resolution_height) : 'N/A';
            const reasons = ch.alert_reasons || [];
            const reasonText = reasons.length ? reasons.join(' · ') : 'Dentro de umbrales';
            const badge = ch.is_error
                ? `<span class="badge err" title="${reasonText}">⚠ Alerta</span><div class="reason">${reasonText}</div>`
                : `<span class="badge ok" title="${reasonText}">● OK</span>`;
            return `<tr class="${ch.is_error ? 'row-err' : ''}">
                <td><strong>${ch.channel}</strong></td>
                <td style="color:var(--muted)">${ch.timestamp || '—'}</td>
                <td>${fmt(ch.buffer_ms, ' ms')}</td>
                <td>${fmt(ch.loudness_lufs)}</td>
                <td>${fmt(ch.black_screen_percentage, '%')}</td>
                <td>${res}</td>
                <td>${badge}</td>
            </tr>`;
        }).join('');
    }

    // ---- Main poll ----
    function updateDash() {
        fetch('/api/status').then(r => r.json()).then(data => {
            document.getElementById('hb').textContent = 'actualizado ' + (data.timestamp ? data.timestamp.split(' ')[1] : '');
            document.getElementById('val-channel').textContent = data.current_channel || 'N/A';
            document.getElementById('val-event').textContent = data.last_event || '—';
            document.getElementById('val-time').textContent = data.timestamp || '—';
            const m = data.last_metrics;
            if (m) {
                document.getElementById('val-buffer').textContent = fmt(m.buffer_ms);
                document.getElementById('val-loudness').textContent = fmt(m.loudness_lufs);
                document.getElementById('val-black').textContent = fmt(m.black_screen_percentage);
                document.getElementById('val-res').textContent = m.resolution_width ? (m.resolution_width + '×' + m.resolution_height) : 'N/A';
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
            const buffers = data.map(c => c.buffer_ms).filter(v => typeof v === 'number');
            const avg = buffers.length ? Math.round(buffers.reduce((a,b)=>a+b,0)/buffers.length) : '—';
            document.getElementById('k-total').textContent = total;
            document.getElementById('k-ok').textContent = total - errs;
            document.getElementById('k-err').textContent = errs;
            document.getElementById('k-buffer').textContent = avg;
            healthChart.data.datasets[0].data = [total - errs, errs];
            healthChart.update('none');
            renderChannels();
        });

        fetch('/api/history?limit=40').then(r => r.json()).then(rows => {
            if (!Array.isArray(rows)) return;
            bufferChart.data.labels = rows.map(r => (r.timestamp || '').split(' ')[1] || '');
            bufferChart.data.datasets[0].data = rows.map(r => r.buffer_ms);
            bufferChart.update('none');
        });
    }

    // ---- Control center ----
    function postCtl(url) {
        return fetch(url, { method: 'POST' }).then(r => r.json());
    }
    function ctlBrowser() { postCtl('/api/browser/open').then(r => { showToast(r.message, r.ok); refreshControl(); }); }
    function ctlStart()   { postCtl('/api/monitor/start').then(r => { showToast(r.message, r.ok !== false); refreshControl(); }); }
    function ctlStop()    { postCtl('/api/monitor/stop').then(r => { showToast(r.message, r.ok); refreshControl(); }); }

    function refreshControl() {
        fetch('/api/control').then(r => r.json()).then(s => {
            const b = document.getElementById('st-browser');
            const m = document.getElementById('st-monitor');
            b.textContent = 'Navegador: ' + (s.browser_up ? 'Abierto' : 'Cerrado');
            b.className = 'badge ' + (s.browser_up ? 'ok' : 'err');
            m.textContent = 'Monitor: ' + (s.monitor_running ? 'Corriendo' : 'Detenido');
            m.className = 'badge ' + (s.monitor_running ? 'ok' : 'err');
            document.getElementById('btn-browser').disabled = s.browser_up;
            document.getElementById('btn-start').disabled = !s.browser_up || s.monitor_running;
            document.getElementById('btn-stop').disabled = !s.monitor_running;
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
    data = request.json
    save_env(data)
    return jsonify({"message": "Configuración guardada correctamente."})

@app.route('/api/control')
def control_status():
    return jsonify({
        'browser_up': is_browser_up(),
        'monitor_running': is_monitor_running(),
    })


@app.route('/api/browser/open', methods=['POST'])
def browser_open():
    """Launch a real Edge with remote debugging so the user can log into WIN."""
    if is_browser_up():
        return jsonify({'ok': True, 'message': 'El navegador ya está abierto. Inicia sesión si aún no lo hiciste.'})
    edge = find_edge()
    if not edge:
        return jsonify({'ok': False, 'message': 'No se encontró Microsoft Edge en el sistema.'}), 500
    args = [
        edge,
        f'--remote-debugging-port={EDGE_DEBUG_PORT}',
        f'--user-data-dir={EDGE_PROFILE}',
        '--no-first-run',
        '--no-default-browser-check',
        WIN_URL,
    ]
    try:
        subprocess.Popen(args)
    except Exception as e:
        return jsonify({'ok': False, 'message': f'No se pudo abrir Edge: {e}'}), 500
    return jsonify({'ok': True, 'message': 'Edge abierto. Inicia sesión en WIN, elige tu perfil y luego pulsa "Iniciar monitoreo".'})


@app.route('/api/monitor/start', methods=['POST'])
def monitor_start():
    if is_monitor_running():
        return jsonify({'ok': True, 'message': 'El monitor ya está corriendo.'})
    if not is_browser_up():
        return jsonify({'ok': False, 'message': 'Primero abre el navegador e inicia sesión en WIN.'}), 400
    env = os.environ.copy()
    env['CDP_ENDPOINT'] = CDP_ENDPOINT  # tells monitor.py to attach instead of launching
    try:
        _procs['monitor'] = subprocess.Popen(
            [sys.executable, os.path.join(SRC_DIR, 'monitor.py')],
            env=env, cwd=BASE_DIR,
        )
    except Exception as e:
        return jsonify({'ok': False, 'message': f'No se pudo iniciar el monitor: {e}'}), 500
    return jsonify({'ok': True, 'message': 'Monitor iniciado. El escaneo comenzará en unos segundos.'})


@app.route('/api/monitor/stop', methods=['POST'])
def monitor_stop():
    # Kill via the PID lock file (works even if launched by a previous dashboard).
    pid = _read_monitor_pid()
    if pid and _pid_alive(pid):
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
    return jsonify({'ok': True, 'message': 'Monitor detenido.'})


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
            SELECT timestamp, channel, buffer_ms, black_screen_percentage,
                   loudness_lufs, resolution_width, resolution_height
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
        
        black_limit = 100 - BLACK_SCREEN_PERCENTAGE
        summary = []
        for r in rows:
            d = dict(r)
            # Build human-readable reasons for any threshold breach.
            reasons = []
            if d['buffer_ms'] and d['buffer_ms'] > MAX_BUFFER_MS:
                reasons.append(f"Zapping {round(d['buffer_ms'])} ms supera el umbral de {MAX_BUFFER_MS} ms")
            if d['loudness_lufs'] and d['loudness_lufs'] < MIN_LOUDNESS_LUFS:
                reasons.append(f"Volumen {d['loudness_lufs']} LUFS por debajo del mínimo {MIN_LOUDNESS_LUFS} LUFS")
            if d['black_screen_percentage'] and d['black_screen_percentage'] > black_limit:
                reasons.append(f"Pantalla negra {d['black_screen_percentage']}% supera el límite de {round(black_limit, 1)}%")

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
