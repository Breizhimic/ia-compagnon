# Installe les taches planifiees du projet.
#   .\scripts\installer-taches.ps1
#   .\scripts\installer-taches.ps1 -Desinstaller
#
# Deux taches, toutes deux sous le compte de session (pas SYSTEM) : le backend
# a besoin du profil utilisateur pour joindre Ollama et le proxy Tailscale.

param([switch]$Desinstaller)

$ErrorActionPreference = "Stop"
$racine = Split-Path $PSScriptRoot -Parent
$python = Join-Path $racine ".venv\Scripts\pythonw.exe"

$TACHE_BACKEND = "Compagnon - backend au demarrage"
$TACHE_BACKUP = "Compagnon - sauvegarde nocturne"

if ($Desinstaller) {
    foreach ($nom in $TACHE_BACKEND, $TACHE_BACKUP) {
        if (Get-ScheduledTask -TaskName $nom -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $nom -Confirm:$false
            Write-Host "  supprimee : $nom" -ForegroundColor Yellow
        }
    }
    return
}

if (-not (Test-Path $python)) {
    throw "Environnement virtuel absent. Lance .\run.ps1 une premiere fois."
}

# pythonw plutot que python : pas de fenetre de console au demarrage de la
# session. Les journaux passent par le fichier ci-dessous.
$journal = Join-Path $racine "data\backend.log"

$action = New-ScheduledTaskAction `
    -Execute $python `
    -Argument "-m app.main" `
    -WorkingDirectory $racine

# A l'ouverture de session, avec une minute de retard : Ollama et Tailscale
# demarrent eux aussi a ce moment-la, et le backend les cherche des sa
# premiere seconde.
$declencheur = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$declencheur.Delay = "PT1M"

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

# Sur batterie aussi : c'est un portable, et Christina doit rester joignable
# depuis le telephone. Pas de limite de duree - le backend tourne en continu.
# Redemarrage automatique si le processus meurt.
$reglages = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -DontStopOnIdleEnd `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 2) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TACHE_BACKEND `
    -Description "Demarre le backend de l'IA compagnon a l'ouverture de session. Journal : $journal" `
    -Action $action -Trigger $declencheur -Principal $principal -Settings $reglages `
    -Force | Out-Null

Write-Host ""
Write-Host "  Tache installee : $TACHE_BACKEND" -ForegroundColor Green
Write-Host "  Demarrage        : ouverture de session + 1 min" -ForegroundColor Gray
Write-Host "  Journal          : $journal" -ForegroundColor Gray
Write-Host ""
Write-Host "  Demarrer maintenant :  Start-ScheduledTask -TaskName '$TACHE_BACKEND'" -ForegroundColor Gray
Write-Host "  Arreter             :  Stop-ScheduledTask  -TaskName '$TACHE_BACKEND'" -ForegroundColor Gray
Write-Host "  Desinstaller        :  .\scripts\installer-taches.ps1 -Desinstaller" -ForegroundColor Gray
Write-Host ""
