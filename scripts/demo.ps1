# Prépare et lance l'API sur la base de DÉMONSTRATION (api/demo.db), jamais sur la base de travail.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1          # recrée puis lance
#   powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1 -Garder  # relance sans recréer
#
# (Windows bloque les scripts par défaut ; « Bypass » ne vaut que pour ce lancement.)
#
# Le back-office (web) se lance à part, comme d'habitude : il parle à l'API du port 8000.
# Pour revenir à la base de travail : Ctrl+C ici, puis relancer l'API normalement.

param([switch]$Garder)
$ErrorActionPreference = "Stop"

$api = Resolve-Path (Join-Path $PSScriptRoot "..\api")
$python = Join-Path $api ".venv\Scripts\python.exe"
Set-Location $api

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Le port 8000 est déjà utilisé : arrêtez d'abord l'API en cours." -ForegroundColor Red
    exit 1
}

$env:CLAIMPILOT_DATABASE_URL = "sqlite:///./demo.db"
$env:CLAIMPILOT_STORAGE_DIR = "./storage-demo"

if (-not $Garder) {
    # Seuls les fichiers de démo sont supprimés.
    Remove-Item -LiteralPath (Join-Path $api "demo.db") -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $api "storage-demo") -Recurse -Force -ErrorAction SilentlyContinue
    & $python -m claimpilot.cli seed-demo
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host ""
Write-Host "API de démo sur http://127.0.0.1:8000 (base demo.db). Ctrl+C pour arrêter." -ForegroundColor Green
& $python -m uvicorn claimpilot.main:create_app --factory --host 127.0.0.1 --port 8000
