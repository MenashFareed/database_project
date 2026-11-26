. "$PSScriptRoot/compose.ps1"

$answer = Read-Host 'This deletes PostgreSQL, Redis, and Redis Insight data for the current Compose project. Type RESET to continue'
if ($answer -cne 'RESET') {
    Write-Host 'Reset cancelled.'
    return
}
Invoke-Compose --profile tools down --volumes
