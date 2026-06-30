# Levanta el dashboard web en http://localhost:5002
$root = Split-Path $PSScriptRoot -Parent
Set-Location -Path $root
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[ERROR] No se encontro el entorno virtual. Ejecuta primero .\scripts\setup.ps1" -ForegroundColor Red
    exit 1
}
Write-Host "Dashboard disponible en http://localhost:5002" -ForegroundColor Cyan
& "$root\.venv\Scripts\python.exe" "$root\src\server.py"
