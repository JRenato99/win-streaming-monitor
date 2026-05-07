# WIN TV Streaming Monitor

## Objetivo
El **WIN TV Streaming Monitor** es un agente de monitoreo sintético automatizado 24/7 diseñado para la plataforma WIN TV (https://go.wintv.pe/). Su objetivo principal es evaluar la Calidad de Experiencia (QoE) de los canales de TV en vivo de manera continua. Para ello, navega por los canales y recolecta métricas críticas en tiempo real como el tiempo de Zapping/Buffer, niveles de volumen (Loudness en LUFS), y detección de pantallas negras, alertando sobre anomalías o caídas de señal.

## Funcionalidad
El agente opera de manera autónoma con las siguientes características clave:
1. **Zapping Automatizado:** Utiliza Playwright para iniciar sesión y hacer un bucle infinito (zapping) a través de una lista de canales definidos en `canales.csv`. Optimiza la navegación aprovechando los *hashes* de Single Page Application (SPA).
2. **Medición de Zapping/Buffer:** Inyecta código JavaScript para detectar cuándo el elemento `<video>` inicia la reproducción y mide el tiempo exacto en milisegundos.
3. **Análisis de Pantalla Negra:** Toma capturas de pantalla del video y utiliza OpenCV para medir el porcentaje de píxeles oscuros (luminancia < 13). Si supera el umbral, se marca como error de pantalla negra.
4. **Análisis de Volumen (Loudness):** Intercepta el tráfico de red para descargar segmentos de audio (`.ts`, `.m4s`, `.aac`), los procesa con FFmpeg y analiza el volumen en LUFS utilizando `pyloudnorm`.
5. **Dashboard Web y GUI:** 
   - Proporciona un dashboard en vivo (Flask en `server.py`) accesible vía web para monitorear el estado actual, logs recientes y un resumen histórico por canal.
   - Incluye una interfaz gráfica de escritorio (Tkinter en `gui.py`) para configurar credenciales, umbrales y alertas de Telegram.
6. **Alertas:** Registra eventos silenciosamente en `monitor.log` y envía alertas por Telegram únicamente cuando las métricas superan los umbrales configurados.

## Desarrollo
El proyecto está desarrollado en **Python 3** bajo un enfoque modular y enfocado en la eficiencia de recursos y la resiliencia:
- **Tecnologías Core:** Playwright (navegación Headless), Flask (Dashboard), SQLite3 (Base de datos histórica `metrics.db`).
- **Procesamiento Multimedia:** `opencv-python` y `numpy` para procesamiento de imágenes. `ffmpeg-python`, `soundfile` y `pyloudnorm` para extracción y análisis de audio.
- **Resiliencia 24/7:** El ciclo principal en `monitor.py` cuenta con bloques `try/except` globales. Si el navegador Chromium se cierra o crashea inesperadamente, el agente espera 10 segundos y reinicia el proceso automáticamente.
- **Optimización Headless:** Para ahorrar memoria RAM en el servidor/laptop (Ubuntu 24.04), Playwright se ejecuta forzosamente con el flag `--headless=new` y contexto persistente para no perder la sesión.
- **Modularidad:** Cada métrica se calcula en funciones independientes dentro de `metrics.py`, garantizando un código limpio y fácil de mantener.

## Instalación y Ejecución
1. Instalar dependencias: `pip install -r requirements.txt`
2. Instalar navegadores de Playwright: `playwright install chromium`
3. Instalar FFmpeg en el sistema operativo: `sudo apt install ffmpeg` (en Ubuntu/Debian)
4. Configurar variables de entorno en el archivo `.env` o a través de `python gui.py`.
5. Ejecutar el monitor: `python monitor.py`
6. (Opcional) Ejecutar el dashboard web: `python server.py` (accesible en `http://localhost:5000`)
