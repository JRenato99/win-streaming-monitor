# WIN TV Streaming Monitor (QoE 24/7)

Un sistema de monitoreo sintético automatizado 24/7 construido en Python para medir la Calidad de Experiencia (QoE) y Calidad de Servicio (QoS) de la plataforma OTT de WIN TV.

## 🚀 Características Principales

- **Zapping Automatizado:** Utiliza Playwright para navegar automáticamente a través de la lista de canales como si fuera un usuario real.
- **Login real, no automatizado:** En Windows el monitor se *engancha* (vía CDP) a una ventana real de Microsoft Edge en la que el usuario inicia sesión a mano. Para WIN es indistinguible de un usuario normal (`navigator.webdriver = false`), evitando los bloqueos anti-bot que sí detectan un navegador controlado por automatización.
- **Análisis de Video (OpenCV):** Toma capturas de pantalla de la reproducción para detectar porcentajes de "pantalla negra" y evitar emisiones corruptas.
- **Análisis de Audio (FFmpeg):** Intercepta segmentos de tráfico de red para analizar los niveles de volumen en LUFS.
- **Métricas de Latencia:** Mide los tiempos de "Buffer" exactos desde que se hace clic en un canal hasta que la reproducción empieza.
- **Dashboard en Vivo:** Interfaz web (Flask + HTML/CSS/JS + Chart.js) con tema día/noche, KPIs, gráficos y un **centro de control** para abrir el navegador, iniciar/detener el monitor y borrar el historial — todo sin tocar la terminal.
- **Alertas por Telegram:** Integración con la API de Telegram para notificar sobre caídas, altos tiempos de carga o pantallas negras.

## 🗂️ Estructura del Proyecto

```
ScannerWinTV/
├── src/                  # Código fuente
│   ├── server.py         # Servidor Flask: dashboard + API + centro de control (puerto 5002)
│   ├── monitor.py        # Loop 24/7: recorre canales.csv y mide cada canal
│   ├── browser.py        # Lanzador de navegador centralizado (Edge/CDP en Windows, WebKit en macOS/Linux)
│   ├── metrics.py        # Análisis de pantalla negra (OpenCV) y loudness (FFmpeg/LUFS)
│   ├── database.py       # Acceso a SQLite (metrics.db)
│   ├── config.py         # Variables de entorno, logger, rutas centralizadas
│   ├── manual_login.py   # Login manual standalone (alternativa a hacerlo desde el dashboard)
│   ├── doctor.py         # Diagnóstico del entorno (librerías, ffmpeg, .env)
│   └── verify_setup.py   # Smoke test rápido tras instalar
├── scripts/              # Automatización de instalación/arranque (PowerShell, Windows)
│   ├── setup.ps1
│   ├── run_dashboard.ps1
│   ├── run_monitor.ps1
│   └── run_login.ps1
├── canales.csv           # Lista de canales a monitorear (dato, no código)
├── requirements.txt
├── .env / .env.example   # Credenciales y configuración (NO se versiona .env)
└── metrics.db, monitor.log, status.json, monitor.pid   # Generados en runtime (gitignored)
```

El código (`src/`) está separado de los datos/runtime (raíz del proyecto): `.env`, `canales.csv`, la base de datos, los logs y los perfiles de navegador (`playwright_data/`, `edge_profile/`) viven en la raíz para que sean fáciles de ubicar y nunca se confundan con el código fuente.

## ⚙️ Requisitos y Dependencias

- **Python 3.8+** (probado también en 3.14 en Windows).
- **Microsoft Edge** instalado (Windows) — el monitor lo usa vía Playwright para reproducir los streams con sus códecs H.264/HLS y DRM. En macOS/Linux se usa WebKit (`playwright install webkit`).
- **FFmpeg**: no requiere instalación manual. El proyecto usa `imageio-ffmpeg` (binario embebido) como fallback automático. Si prefieres tu propio FFmpeg del sistema o uno específico, define `FFMPEG_BINARY` en el `.env`.
- Dependencias de Python en `requirements.txt` (Playwright, OpenCV, NumPy, Flask, pyloudnorm, soundfile, ffmpeg-python, imageio-ffmpeg, python-dotenv, requests).

## 🛠️ Instalación y Uso

### 🪟 Windows (recomendado para este entorno)

Hay scripts de PowerShell que automatizan todo. Desde la carpeta del proyecto:

```powershell
# 1. Instalación completa (venv + dependencias + .env)
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1

# 2. Edita .env con tus credenciales de WIN TV
notepad .env

# 3. Levanta el dashboard
.\scripts\run_dashboard.ps1     # -> http://localhost:5002
```

Desde el dashboard, usa el **🎛️ Centro de control**: `① Abrir navegador e iniciar sesión` (abre un Edge real, inicias sesión tú mismo) → `② Iniciar monitoreo` (arranca el escaneo 24/7 enganchado a esa sesión).

> Si PowerShell bloquea los scripts, ejecútalos con `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1`.

#### Pasos manuales (Windows, sin scripts)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # luego edita .env
python src\server.py          # -> http://localhost:5002, usa el centro de control
```

### 🍎 macOS / Linux

En macOS/Linux el monitor usa WebKit con login automatizado (no hay integración CDP con Edge):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install webkit
cp .env.example .env          # luego edita .env
python src/manual_login.py    # Inicio de sesión manual (una sola vez)
python src/monitor.py         # Monitor 24/7
python src/server.py          # Dashboard -> http://localhost:5002
```

> El login manual evita bloqueos de Cloudflare o "dispositivo desconocido". Cierra el navegador una vez cargada la lista de canales; la sesión queda guardada en `playwright_data/`.

## 📝 Autor y Licencia
Desarrollado para la monitorización de infraestructura de video de WIN.
