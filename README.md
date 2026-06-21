# WIN TV Streaming Monitor (QoE 24/7)

Un sistema de monitoreo sintético automatizado 24/7 construido en Python para medir la Calidad de Experiencia (QoE) y Calidad de Servicio (QoS) de la plataforma OTT de WIN TV.

## 🚀 Características Principales

- **Zapping Automatizado:** Utiliza Playwright para navegar automáticamente a través de la lista de canales como si fuera un usuario real.
- **Evasión Anti-Bot (Stealth):** Implementa técnicas avanzadas para eludir los bloqueos de Cloudflare Turnstile, utilizando sesiones persistentes y ocultación de variables de automatización (webdriver).
- **Análisis de Video (OpenCV):** Toma capturas de pantalla de la reproducción para detectar porcentajes de "pantalla negra" y evitar emisiones corruptas.
- **Análisis de Audio (FFmpeg):** Intercepta segmentos de tráfico de red para analizar los niveles de volumen en LUFS.
- **Métricas de Latencia:** Mide los tiempos de "Buffer" exactos desde que se hace clic en un canal hasta que la reproducción empieza.
- **Dashboard en Vivo:** Interfaz web construida con Flask y Bootstrap 5 para visualizar las métricas en tiempo real.
- **Alertas por Telegram:** Integración con la API de Telegram para notificar sobre caídas, altos tiempos de carga o pantallas negras.

## 🏗️ Arquitectura del Proyecto

El sistema está dividido en varios módulos para asegurar escalabilidad y separación de responsabilidades:

- `monitor.py`: El script principal de automatización (Playwright). Itera sobre los canales, lanza los eventos y recolecta los datos.
- `server.py`: Servidor web Flask que expone la interfaz de usuario en el puerto `5002` y proporciona APIs en tiempo real.
- `metrics.py`: Módulo matemático/analítico que usa OpenCV y FFmpeg para procesar la imagen y el sonido de los canales.
- `database.py`: Gestiona la base de datos local SQLite (`metrics.db`), guardando todo el historial con la zona horaria local.
- `manual_login.py`: Script auxiliar que permite iniciar sesión a mano para validar cookies y esquivar las barreras anti-bot.
- `config.py`: Gestor centralizado de variables de entorno y configuración.

## ⚙️ Requisitos y Dependencias

- **Python 3.8+**
- **Playwright** (Navegadores instalados: `playwright install`)
- **FFmpeg** (Instalado a nivel sistema de macOS/Linux)
- Dependencias de Python (`requirements.txt`):
  - `playwright`
  - `opencv-python`
  - `numpy`
  - `Flask`
  - `python-dotenv`

## 🛠️ Instalación y Uso

1. **Configurar el entorno:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   playwright install
   ```

2. **Inicio de Sesión (Una sola vez):**
   Para evitar bloqueos por parte de Cloudflare o por "dispositivo desconocido", ejecuta primero el inicio de sesión manual y loguéate con tus credenciales:
   ```bash
   python manual_login.py
   ```
   *Cierra el navegador una vez cargada la lista de canales.*

3. **Iniciar el Monitor (Segundo Plano):**
   ```bash
   python monitor.py
   ```

4. **Levantar el Dashboard:**
   ```bash
   python server.py
   ```
   Accede a `http://localhost:5002` en tu navegador.

## 📝 Autor y Licencia
Desarrollado para la monitorización de infraestructura de video de WIN.
