# Inicio de sesion manual (guarda la sesion en playwright_data/)
$root = Split-Path $PSScriptRoot -Parent
Set-Location -Path $root
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[ERROR] No se encontro el entorno virtual. Ejecuta primero .\scripts\setup.ps1" -ForegroundColor Red
    exit 1
}
& "$root\.venv\Scripts\python.exe" "$root\src\manual_login.py"
