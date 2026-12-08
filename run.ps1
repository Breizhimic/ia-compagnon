# Demarre le backend. Cree le venv et installe les dependances au premier
# lancement, et arrete proprement une instance deja en cours.
#   .\run.ps1
#   .\run.ps1 -Test    bac a sable : base separee, sans push ni proactivite
#
# Le mode test existe parce que l'inverse a deja coute cher. Des messages de
# developpement melanges a la vraie conversation ont pollue la memoire de
# Christina - les six faits qu'elle connaissait de l'utilisateur venaient tous de mes
# tests - et ont fausse ses reponses pendant des jours avant qu'on comprenne.

param([switch]$Test)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Le port est peut-etre encore occupe par une instance precedente : on
# l'arrete plutot que d'echouer sur "address already in use".
$port = 8393
if (Test-Path ".env") {
    $ligne = Select-String -Path ".env" -Pattern "^PORT=(\d+)" | Select-Object -First 1
    if ($ligne) { $port = [int]$ligne.Matches[0].Groups[1].Value }
}

if ($Test) {
    # Ces variables priment sur le .env : python-dotenv ne remplace jamais une
    # variable deja presente dans l'environnement.
    $port = 8394
    $env:PORT = "$port"
    $env:DB_PATH = "data/test-compagnon.db"
    $env:LOG_FICHIER = "data/test-backend.log"
    $env:PROACTIF_ACTIF = "0"   # aucun message spontane pendant un test
    $env:PUSH_ACTIF = "0"       # et surtout aucune notification sur le telephone

    Write-Host ""
    Write-Host "  BAC A SABLE" -ForegroundColor Magenta
    Write-Host "  base        : data/test-compagnon.db (vide au premier lancement)" -ForegroundColor Gray
    Write-Host "  port        : $port  -  la production continue sur 8393" -ForegroundColor Gray
    Write-Host "  proactivite : desactivee" -ForegroundColor Gray
    Write-Host "  push        : desactive" -ForegroundColor Gray
    Write-Host "  interface   : http://localhost:$port" -ForegroundColor Gray
    Write-Host ""
}
else {
    # La tache planifiee d'abord : elle est reglee pour relancer le backend s'il
    # meurt, et tuer son processus sans l'arreter la ferait revenir deux minutes
    # plus tard sur un port desormais occupe par cette instance-ci.
    $tache = Get-ScheduledTask -TaskName "Compagnon - backend au demarrage" -ErrorAction SilentlyContinue
    if ($tache -and $tache.State -eq "Running") {
        Write-Host "Arret de la tache planifiee..." -ForegroundColor Yellow
        Stop-ScheduledTask -TaskName "Compagnon - backend au demarrage"
        Start-Sleep -Milliseconds 800
    }
}

$occupant = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($occupant) {
    # $pid est une variable automatique en lecture seule : ne pas l'utiliser ici.
    foreach ($procId in ($occupant.OwningProcess | Select-Object -Unique)) {
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($proc) {
            Write-Host "Arret de l'instance en cours (PID $procId)..." -ForegroundColor Yellow
            Stop-Process -Id $procId -Force
        }
    }
    Start-Sleep -Milliseconds 800
}

if (-not (Test-Path ".venv")) {
    Write-Host "Creation de l'environnement virtuel..." -ForegroundColor Cyan
    python -m venv .venv
    & .\.venv\Scripts\python.exe -m pip install --upgrade pip --quiet
    & .\.venv\Scripts\python.exe -m pip install -r requirements.txt

    # kokoro-onnx tire onnxruntime (processeur), qui ne peut pas coexister
    # avec onnxruntime-gpu : le premier importe gagne, et la synthese repasse
    # sur le processeur sans le moindre message. On retire donc le doublon.
    $cpu = & .\.venv\Scripts\python.exe -m pip show onnxruntime 2>$null
    if ($cpu) {
        Write-Host "Retrait d'onnxruntime CPU (double d'onnxruntime-gpu)..." -ForegroundColor Cyan
        & .\.venv\Scripts\python.exe -m pip uninstall -y onnxruntime --quiet
    }
}

if (-not (Test-Path ".env")) {
    Write-Host "Fichier .env absent." -ForegroundColor Yellow
    Copy-Item ".env.example" ".env"
    $token = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
    (Get-Content ".env") -replace "^AUTH_TOKEN=$", "AUTH_TOKEN=$token" | Set-Content ".env" -Encoding utf8
    Write-Host ""
    Write-Host "  .env cree avec un token genere :" -ForegroundColor Green
    Write-Host "  $token" -ForegroundColor White
    Write-Host ""
    Write-Host "  Garde-le, c'est lui qu'il faudra coller dans l'interface." -ForegroundColor Green
    Write-Host ""
}

& .\.venv\Scripts\python.exe -m app.main
