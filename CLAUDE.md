# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Qué es este proyecto

Monitor sintético 24/7 de QoE/QoS para la plataforma OTT de WIN TV. Automatiza "zapping" entre canales con Playwright, mide tiempos de buffer, detecta pantallas negras (OpenCV) y mide loudness de audio (FFmpeg/LUFS), guarda métricas en SQLite y expone un dashboard web (Flask) con centro de control y alertas por Telegram.

## Comandos comunes

### Setup inicial (Windows, recomendado)

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1   # crea venv, instala deps, prepara .env
notepad .env                                                    # completar credenciales
.\scripts\run_dashboard.ps1                                     # levanta dashboard -> http://localhost:5002
```

Si PowerShell bloquea los scripts, siempre invocarlos con `-ExecutionPolicy Bypass -File`.

### Setup manual (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # luego editar .env
python src\server.py             # dashboard -> http://localhost:5002
```

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install webkit
cp .env.example .env
python src/manual_login.py       # login manual una sola vez
python src/monitor.py            # monitor 24/7
python src/server.py             # dashboard
```

### Otros scripts útiles

- `scripts\run_monitor.ps1` — arranca solo el loop de monitoreo.
- `scripts\run_login.ps1` — arranca solo el login manual.
- `python src\doctor.py` — diagnóstico del entorno (librerías, ffmpeg, .env).
- `python src\verify_setup.py` — smoke test rápido tras instalar.

En Windows, el flujo normal es todo vía el dashboard: sección **Centro de control** → "① Abrir navegador e iniciar sesión" (abre un Edge real, login manual del usuario) → "② Iniciar monitoreo" (arranca el escaneo 24/7 enganchado a esa sesión ya autenticada).

### Variables de entorno (`.env`, ver `.env.example`)

- `WIN_EMAIL`, `WIN_PASSWORD`, `WIN_PROFILE` — credenciales/perfil de WIN TV.
- `MAX_ZAPPING_MS`, `MIN_LOUDNESS_LUFS`, `BLACK_SCREEN_PERCENTAGE` — umbrales de alerta.
- `AV_SYNC_WARNING_MS`, `AV_SYNC_CRITICAL_MS` — umbrales de desfase audio/video (lip-sync, ITU-R BT.1359).
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` — alertas por Telegram (opcional).
- `BROWSER_ENGINE`, `BROWSER_CHANNEL` — motor de navegador (opcional; default `chromium`/`msedge` en Windows, `webkit` en macOS/Linux).
- `FFMPEG_BINARY` — ruta explícita a ffmpeg (opcional; si no se define usa el del PATH o el binario embebido de `imageio-ffmpeg`).
- `USER_AGENT` — user agent a usar (opcional, tiene default según motor).

No copiar valores reales de `.env` a ningún archivo versionado.

## Arquitectura de alto nivel

- **`src/config.py`** — punto central: carga `.env`, configura logging a `monitor.log`, resuelve el binario de ffmpeg, define el motor de navegador por plataforma y expone rutas (`CHANNELS_CSV`, `DB_PATH`) y umbrales.
- **`src/browser.py`** — lanzador único de Playwright (`launch_persistent`), usado tanto por `monitor.py` como por `manual_login.py`. En Windows lanza Chromium con `channel=msedge` (Edge real, con codecs H.264/HLS y DRM que WebKit no trae) sobre un contexto persistente en `playwright_data/`; en macOS/Linux usa WebKit. Inyecta un script para ocultar `navigator.webdriver` y reducir detección anti-bot.
- **Login real, no automatizado**: en Windows el monitor se engancha (vía CDP/Playwright) a una ventana real de Edge donde el usuario inicia sesión a mano — evita bloqueos anti-bot porque no parece un navegador controlado. La sesión persiste en `playwright_data/` (y hay un `edge_profile/` en la raíz para el perfil de Edge).
- **`src/monitor.py`** — loop 24/7 que recorre `canales.csv` y mide cada canal (buffer, pantalla negra, loudness, A/V sync).
- **`src/metrics.py`** — análisis de video (OpenCV, % pantalla negra) y de audio (FFmpeg/pyloudnorm, LUFS) a partir de capturas/segmentos de tráfico.
- **`src/database.py`** — acceso a SQLite (`metrics.db`, en la raíz del proyecto).
- **`src/server.py`** — servidor Flask: dashboard (HTML/CSS/JS + Chart.js), API y centro de control (abrir navegador/login, iniciar-detener monitor, borrar historial). Puerto 5002.
- **`src/manual_login.py`** — login manual standalone (alternativa a hacerlo desde el dashboard).
- **`src/doctor.py`** / **`src/verify_setup.py`** — utilidades de diagnóstico/smoke test.

**Separación código/datos**: el código vive en `src/`; los datos y artefactos de runtime (`.env`, `canales.csv`, `metrics.db`, `monitor.log`, `status.json`, `playwright_data/`, `edge_profile/`) viven en la raíz del proyecto, fuera de `src/`, y en su mayoría están gitignored.

## Notas del entorno de Claude Code

- `.claude/launch.json` define una configuración de lanzamiento llamada "dashboard" que corre `python server.py` en el puerto 5002 (asume cwd en `src/`).
