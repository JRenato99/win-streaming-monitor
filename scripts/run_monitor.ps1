# Arranca el monitor sintetico 24/7
$root = Split-Path $PSScriptRoot -Parent
Set-Location -Path $root
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[ERROR] No se encontro el entorno virtual. Ejecuta primero .\scripts\setup.ps1" -ForegroundColor Red
    exit 1
}
& "$root\.venv\Scripts\python.exe" "$root\src\monitor.py"
