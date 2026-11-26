. "$PSScriptRoot/compose.ps1"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker Desktop with Linux containers is required.'
}
Invoke-Compose version
& docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Start Docker Desktop and wait for its daemon.'
}
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
& "$PSScriptRoot/start.ps1"
