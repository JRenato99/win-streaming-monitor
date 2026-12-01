# 📺 Guía para Levantar: ScannerWinTV

Sistema de monitoreo sintético automatizado 24/7 de Calidad de Experiencia (QoE) y Calidad de Servicio (QoS) para la plataforma OTT de WIN TV.

---

## ⚡ Pasos Rápidos para Levantar el Proyecto

### 1. Abrir la terminal en la carpeta del proyecto
Abre PowerShell y navega hasta la raíz del proyecto:
```powershell
cd "C:\Users\jsolanos\OneDrive - WI-NET TELECOM\Proyectos Varios\ScannerWinTV"
```

### 2. Iniciar el Servidor / Dashboard Web
Ejecuta el script de inicio (usando bypass de políticas si PowerShell restringe scripts):
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_dashboard.ps1
```
> **Alternativa directa con Python:**
> ```powershell
> .\.venv\Scripts\python.exe src\server.py
> ```

El servidor web quedará activo en:
👉 **[http://localhost:5002](http://localhost:5002)**

---

## 🎛️ Operación desde el Dashboard Web (Flujo de Monitoreo)

Una vez abierto el dashboard en **http://localhost:5002**:

1. **Paso ① - Abrir navegador e iniciar sesión:**
   - Haz clic en el botón **`① Abrir navegador e iniciar sesión`**.
   - Se abrirá una ventana de **Microsoft Edge** conectada al puerto de depuración remota (`9222`) usando el perfil persistente en `edge_profile/`.
   - Si no está autenticado, inicia sesión normalmente en [WIN TV](https://go.wintv.pe/) y selecciona tu perfil. *(Al ser una ventana de Edge real con interacción humana, evita bloqueos anti-bot de Cloudflare)*.

2. **Paso ② - Iniciar monitoreo:**
   - Haz clic en el botón **`② Iniciar monitoreo`**.
   - El proceso `monitor.py` se enganchará automáticamente a la sesión de Edge abierta.
   - Comenzará a escanear los canales de `canales.csv` en paralelo (4 canales simultáneos), reportando en el dashboard:
     - Tiempos de buffer / zapping
     - Detección de pantallas negras (OpenCV)
     - Volumen y Loudness LUFS (FFmpeg)
     - Desfase audio/video (lip-sync)
     - Miniaturas y KPIs en tiempo real

---

## 🛑 Cómo Dar de Baja / Detener el Proyecto

### Desde el Dashboard:
1. Haz clic en **`Detener monitor`** en la sección de control.
2. Cierra la ventana de Edge abierta.
3. Presiona `Ctrl + C` en la ventana de PowerShell donde levantaste el dashboard.

### Desde PowerShell (Forzado / Limpieza rápida de procesos):
```powershell
# Detener el servidor y monitor (Python)
Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "*ScannerWinTV*" } | Stop-Process -Force

# Detener la instancia de Edge vinculada al puerto 9222
Get-NetTCPConnection -LocalPort 9222 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
```

---

## 📋 Resumen de Puertos y URLs
| Componente | Dirección / Puerto | Propósito |
| :--- | :--- | :--- |
| **Dashboard Web** | `http://localhost:5002` | Interfaz gráfica y centro de control |
| **Edge CDP Debug** | `http://127.0.0.1:9222` | Puerto de depuración remota para Playwright |
