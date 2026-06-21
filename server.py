from flask import Flask, render_template_string, jsonify, request
import os
import json
import sqlite3
from config import DB_PATH, MAX_BUFFER_MS, MIN_LOUDNESS_LUFS, BLACK_SCREEN_PERCENTAGE
import logging

# Disable Flask default logging
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(BASE_DIR, '.env')
STATUS_FILE = os.path.join(BASE_DIR, 'status.json')
LOG_FILE = os.path.join(BASE_DIR, 'monitor.log')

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
<html>
<head>
    <title>WIN TV Monitoring Dashboard</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
    <style>
        body { background-color: #f8f9fa; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; }
        .card { border-radius: 15px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); margin-bottom: 20px; }
        .status-header { background: linear-gradient(135deg, #ff6b00 0%, #ff4d00 100%); color: white; padding: 20px; border-radius: 15px 15px 0 0; }
        .metric-value { font-size: 1.5rem; font-weight: bold; color: #ff6b00; }
        .log-container { background-color: #212529; color: #00ff00; padding: 15px; border-radius: 10px; height: 300px; overflow-y: auto; font-family: 'Courier New', Courier, monospace; font-size: 0.85rem; }
        .nav-tabs .nav-link.active { font-weight: bold; border-bottom: 3px solid #ff6b00; }
    </style>
</head>
<body>
    <div class="container py-4">
        <div class="card">
            <div class="status-header text-center">
                <h1 class="mb-0">WIN TV Monitor QoE 24/7</h1>
                <p class="mb-0 opacity-75">Dashboard de Monitoreo Sintético</p>
            </div>
            <div class="card-body">
                <ul class="nav nav-tabs mb-4" id="myTab" role="tablist">
                    <li class="nav-item">
                        <button class="nav-link active" id="dash-tab" data-bs-toggle="tab" data-bs-target="#dash" type="button">Dashboard en Vivo</button>
                    </li>
                    <li class="nav-item">
                        <button class="nav-link" id="config-tab" data-bs-toggle="tab" data-bs-target="#config" type="button">Configuración</button>
                    </li>
                    <li class="nav-item">
                        <button class="nav-link" id="channels-tab" data-bs-toggle="tab" data-bs-target="#channels" type="button">Resumen de Canales</button>
                    </li>
                </ul>
                
                <div class="tab-content" id="myTabContent">
                    <!-- Dashboard Tab -->
                    <div class="tab-pane fade show active" id="dash">
                        <div class="row text-center mb-4">
                            <div class="col-md-4">
                                <div class="p-3 border rounded bg-white">
                                    <small class="text-muted text-uppercase">Canal Actual</small>
                                    <div id="val-channel" class="h4 text-primary">Esperando...</div>
                                </div>
                            </div>
                            <div class="col-md-4">
                                <div class="p-3 border rounded bg-white">
                                    <small class="text-muted text-uppercase">Estado</small>
                                    <div id="val-event" class="h4">---</div>
                                </div>
                            </div>
                            <div class="col-md-4">
                                <div class="p-3 border rounded bg-white">
                                    <small class="text-muted text-uppercase">Última Actualización</small>
                                    <div id="val-time" class="h5">---</div>
                                </div>
                            </div>
                        </div>
                        
                        <div class="row mb-4">
                            <div class="col-md-3">
                                <div class="card p-3 text-center">
                                    <small>Zapping</small>
                                    <div id="val-buffer" class="metric-value">N/A</div>
                                    <small class="text-muted">ms</small>
                                </div>
                            </div>
                            <div class="col-md-3">
                                <div class="card p-3 text-center">
                                    <small>Loudness</small>
                                    <div id="val-loudness" class="metric-value">N/A</div>
                                    <small class="text-muted">LUFS</small>
                                </div>
                            </div>
                            <div class="col-md-3">
                                <div class="card p-3 text-center">
                                    <small>Black Screen</small>
                                    <div id="val-black" class="metric-value">N/A</div>
                                    <small class="text-muted">%</small>
                                </div>
                            </div>
                            <div class="col-md-3">
                                <div class="card p-3 text-center">
                                    <small>Resolución</small>
                                    <div id="val-res" class="metric-value" style="font-size: 1.2rem; padding-top: 5px;">N/A</div>
                                    <small class="text-muted">px</small>
                                </div>
                            </div>
                        </div>
                        
                        <h5>Logs Recientes</h5>
                        <div id="log-area" class="log-container">Cargando logs...</div>
                    </div>
                    
                    <!-- Channels Tab -->
                    <div class="tab-pane fade" id="channels">
                        <div class="table-responsive">
                            <table class="table table-hover align-middle">
                                <thead class="table-dark">
                                    <tr>
                                        <th>Canal</th>
                                        <th>Última Medición</th>
                                        <th>Buffer (ms)</th>
                                        <th>Volumen (LUFS)</th>
                                        <th>Black Screen</th>
                                        <th>Resolución</th>
                                        <th>Estado</th>
                                    </tr>
                                </thead>
                                <tbody id="channels-tbody">
                                    <tr><td colspan="7" class="text-center">Cargando datos históricos...</td></tr>
                                </tbody>
                            </table>
                        </div>
                    </div>
                    
                    <!-- Config Tab -->
                    <div class="tab-pane fade" id="config">
                        <form id="config-form">
                            <h5 class="mb-3">Credenciales WIN TV</h5>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Email</label>
                                <div class="col-sm-9"><input type="text" name="WIN_EMAIL" class="form-control" value="{{ env.WIN_EMAIL }}"></div>
                            </div>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Password</label>
                                <div class="col-sm-9"><input type="password" name="WIN_PASSWORD" class="form-control" value="{{ env.WIN_PASSWORD }}"></div>
                            </div>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Perfil</label>
                                <div class="col-sm-9"><input type="text" name="WIN_PROFILE" class="form-control" value="{{ env.WIN_PROFILE }}"></div>
                            </div>
                            <hr>
                            <h5 class="mb-3">Umbrales de Alerta</h5>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Max Buffer (ms)</label>
                                <div class="col-sm-9"><input type="number" name="MAX_BUFFER_MS" class="form-control" value="{{ env.MAX_BUFFER_MS }}"></div>
                            </div>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Min Loudness (LUFS)</label>
                                <div class="col-sm-9"><input type="number" step="0.1" name="MIN_LOUDNESS_LUFS" class="form-control" value="{{ env.MIN_LOUDNESS_LUFS }}"></div>
                            </div>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Tolerancia Black Screen %</label>
                                <div class="col-sm-9"><input type="number" name="BLACK_SCREEN_PERCENTAGE" class="form-control" value="{{ env.BLACK_SCREEN_PERCENTAGE }}"></div>
                            </div>
                            <hr>
                            <h5 class="mb-3">Telegram Alerts</h5>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Bot Token</label>
                                <div class="col-sm-9"><input type="text" name="TELEGRAM_BOT_TOKEN" class="form-control" value="{{ env.TELEGRAM_BOT_TOKEN }}"></div>
                            </div>
                            <div class="mb-3 row">
                                <label class="col-sm-3 col-form-label">Chat ID</label>
                                <div class="col-sm-9"><input type="text" name="TELEGRAM_CHAT_ID" class="form-control" value="{{ env.TELEGRAM_CHAT_ID }}"></div>
                            </div>
                            <button type="button" onclick="saveConfig()" class="btn btn-primary w-100 py-2">Guardar Cambios</button>
                        </form>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script>
    <script>
        function updateDash() {
            fetch('/api/status')
                .then(r => r.json())
                .then(data => {
                    document.getElementById('val-channel').innerText = data.current_channel || 'N/A';
                    document.getElementById('val-event').innerText = data.last_event || '---';
                    document.getElementById('val-time').innerText = data.timestamp || '---';
                    
                    if (data.last_metrics) {
                        document.getElementById('val-buffer').innerText = data.last_metrics.buffer_ms || 'N/A';
                        document.getElementById('val-loudness').innerText = data.last_metrics.loudness_lufs || 'N/A';
                        document.getElementById('val-black').innerText = data.last_metrics.black_screen_percentage || 'N/A';
                        const res = data.last_metrics.resolution_width ? (data.last_metrics.resolution_width + 'x' + data.last_metrics.resolution_height) : 'N/A';
                        document.getElementById('val-res').innerText = res;
                    }
                });
            
            fetch('/api/logs')
                .then(r => r.json())
                .then(data => {
                    const el = document.getElementById('log-area');
                    el.innerText = data.logs;
                    el.scrollTop = el.scrollHeight;
                });
            
            fetch('/api/channels')
                .then(r => r.json())
                .then(data => {
                    const tbody = document.getElementById('channels-tbody');
                    tbody.innerHTML = '';
                    
                    if (data.error) {
                        tbody.innerHTML = `<tr><td colspan="7" class="text-danger text-center">Error al cargar datos: ${data.error}</td></tr>`;
                        return;
                    }
                    
                    data.forEach(ch => {
                        const isError = ch.is_error;
                        const rowClass = isError ? 'table-danger' : '';
                        const statusIcon = isError ? '⚠️' : '✅';
                        
                        tbody.innerHTML += `
                            <tr class="${rowClass}">
                                <td><strong>${ch.channel}</strong></td>
                                <td><small>${ch.timestamp}</small></td>
                                <td>${ch.buffer_ms || 'N/A'}</td>
                                <td>${ch.loudness_lufs || 'N/A'}</td>
                                <td>${ch.black_screen_percentage || 'N/A'}%</td>
                                <td>${ch.resolution_width ? (ch.resolution_width + 'x' + ch.resolution_height) : 'N/A'}</td>
                                <td>${statusIcon}</td>
                            </tr>
                        `;
                    });
                });
        }

        function saveConfig() {
            const formData = new FormData(document.getElementById('config-form'));
            const data = {};
            formData.forEach((v, k) => data[k] = v);
            
            fetch('/api/config', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            }).then(r => r.json()).then(res => {
                alert(res.message);
            });
        }

        setInterval(updateDash, 2000);
        updateDash();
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
        
        summary = []
        for r in rows:
            d = dict(r)
            # Validation logic
            is_error = False
            if d['buffer_ms'] and d['buffer_ms'] > MAX_BUFFER_MS: is_error = True
            if d['loudness_lufs'] and d['loudness_lufs'] < MIN_LOUDNESS_LUFS: is_error = True
            if d['black_screen_percentage'] and d['black_screen_percentage'] > (100 - BLACK_SCREEN_PERCENTAGE): is_error = True
            
            d['is_error'] = is_error
            summary.append(d)
            
        return jsonify(summary)
    except Exception as e:
        return jsonify({"error": str(e)})

if __name__ == '__main__':
    print("Dashboard iniciado en http://localhost:5002")
    app.run(host='0.0.0.0', port=5002)
