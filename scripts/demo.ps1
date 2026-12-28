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

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Le port 8000 est déjà utilisé : arrêtez d'abord l'API en cours." -ForegroundColor Red
    exit 1
}

# Ces valeurs priment sur api/.env : aucun service réel (WhatsApp, API payante) pendant la démo.
# « Vide » s'écrit avec une espace : PowerShell supprimerait une variable vide, et la valeur
# de api/.env reviendrait. L'API traite une valeur blanche comme « non configurée ».
$vide = " "
$reglages = [ordered]@{
    CLAIMPILOT_DATABASE_URL             = "sqlite:///./demo.db"
    CLAIMPILOT_STORAGE_DIR              = "./storage-demo"
    CLAIMPILOT_MARKET                   = "cima_ci"
    CLAIMPILOT_HOSTING_REGION           = "local-dev"
    CLAIMPILOT_STRICT_HOSTING           = "false"
    CLAIMPILOT_AUTO_CREATE_SCHEMA       = "true"
    CLAIMPILOT_ENABLE_DEV_CHAT          = "true"
    CLAIMPILOT_POLICY_FIXTURES          = "true"
    CLAIMPILOT_EXTRACTOR                = "rules"
    CLAIMPILOT_VISION                   = "demo"  # lectures simulées par seed-demo, hors ligne
    CLAIMPILOT_SMS_PROVIDER             = "simulator"
    CLAIMPILOT_SMS_WEBHOOK_SECRET       = $vide
    CLAIMPILOT_WHATSAPP_VERIFY_TOKEN    = $vide
    CLAIMPILOT_WHATSAPP_APP_SECRET      = $vide
    CLAIMPILOT_WHATSAPP_ACCESS_TOKEN    = $vide
    CLAIMPILOT_WHATSAPP_PHONE_NUMBER_ID = $vide
}

$avant = @{}
foreach ($nom in $reglages.Keys) {
    $avant[$nom] = [Environment]::GetEnvironmentVariable($nom, "Process")
}
$code = 0
Push-Location $api
try {
    foreach ($nom in $reglages.Keys) {
        [Environment]::SetEnvironmentVariable($nom, $reglages[$nom], "Process")
    }

    if (-not $Garder) {
        # Seuls les fichiers de démo sont supprimés. La base d'abord : si elle est verrouillée,
        # on s'arrête ici et la démo existante reste intacte.
        $base = Join-Path $api "demo.db"
        $photos = Join-Path $api "storage-demo"
        try {
            if (Test-Path -LiteralPath $base) { Remove-Item -LiteralPath $base -Force -ErrorAction Stop }
        } catch {
            Write-Host "Impossible de supprimer demo.db : fermez le programme qui l'utilise, puis relancez. La démo existante est intacte." -ForegroundColor Red
            Write-Host $_.Exception.Message
            $code = 1
        }
        if ($code -eq 0) {
            if (Test-Path -LiteralPath $photos) { Remove-Item -LiteralPath $photos -Recurse -Force -ErrorAction Stop }
            & $python -m claimpilot.cli seed-demo
            $code = $LASTEXITCODE
        }
    }

    if ($code -eq 0) {
        Write-Host ""
        Write-Host "API de démo sur http://127.0.0.1:8000 (base demo.db). Ctrl+C pour arrêter." -ForegroundColor Green
        & $python -m uvicorn claimpilot.main:create_app --factory --host 127.0.0.1 --port 8000
        $code = $LASTEXITCODE
    }
} finally {
    # Rendre la fenêtre comme on l'a trouvée, même après Ctrl+C.
    foreach ($nom in $reglages.Keys) {
        [Environment]::SetEnvironmentVariable($nom, $avant[$nom], "Process")
    }
    Pop-Location
}
exit $code
