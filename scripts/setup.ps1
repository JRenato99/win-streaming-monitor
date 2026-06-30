# ===========================================================
#  WIN TV Streaming Monitor - Instalador para Windows
#  Uso:  powershell -ExecutionPolicy Bypass -File .\setup.ps1
# ===========================================================
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location -Path $root

Write-Host "=== WIN TV Streaming Monitor :: Setup (Windows) ===" -ForegroundColor Cyan

# 1. Verificar Python
$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) {
    Write-Host "[ERROR] Python no esta instalado o no esta en el PATH." -ForegroundColor Red
    Write-Host "Descargalo desde https://www.python.org/downloads/ (recomendado 3.11 o 3.12)." -ForegroundColor Yellow
    exit 1
}
$pyver = (python --version)
Write-Host "[OK] $pyver detectado." -ForegroundColor Green

# 2. Crear entorno virtual
if (-not (Test-Path ".venv")) {
    Write-Host "Creando entorno virtual (.venv)..." -ForegroundColor Cyan
    python -m venv .venv
} else {
    Write-Host "[OK] El entorno virtual .venv ya existe." -ForegroundColor Green
}

# 3. Activar e instalar dependencias
Write-Host "Instalando dependencias de Python..." -ForegroundColor Cyan
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt

# 4. Instalar navegadores de Playwright (WebKit)
Write-Host "Instalando navegadores de Playwright (esto puede tardar)..." -ForegroundColor Cyan
& ".\.venv\Scripts\python.exe" -m playwright install webkit

# 5. Crear .env si no existe
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "[OK] Archivo .env creado a partir de .env.example. EDITALO con tus credenciales." -ForegroundColor Yellow
} else {
    Write-Host "[OK] El archivo .env ya existe." -ForegroundColor Green
}

Write-Host ""
Write-Host "=== Instalacion completada ===" -ForegroundColor Green
Write-Host "Siguientes pasos:" -ForegroundColor Cyan
Write-Host "  1. Edita el archivo .env con tus credenciales de WIN TV." -ForegroundColor White
Write-Host "  2. Inicia sesion una vez:   .\scripts\run_login.ps1" -ForegroundColor White
Write-Host "  3. Arranca el monitor:      .\scripts\run_monitor.ps1" -ForegroundColor White
Write-Host "  4. Abre el dashboard:       .\scripts\run_dashboard.ps1  ->  http://localhost:5002" -ForegroundColor White
