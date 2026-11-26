param([switch]$Browser)
. "$PSScriptRoot/compose.ps1"

$project = 'auctionlab-test-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$compose = @('-p', $project, '-f', 'docker-compose.yml', '-f', 'docker-compose.test.yml')
$previousMode = $env:APP_MODE
$previousApiPort = $env:API_PORT
$previousAppPort = $env:APP_PORT
$env:APP_MODE = 'testing'
$env:APP_PORT = '0'
$env:API_PORT = '0'
$service = 'test'
if ($Browser) { $service = 'browser-test' }

try {
    Invoke-Compose @compose run --build --rm $service
} finally {
    & docker compose @compose --profile test down --volumes
    $env:APP_MODE = $previousMode
    $env:API_PORT = $previousApiPort
    $env:APP_PORT = $previousAppPort
}
