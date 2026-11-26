param(
    [ValidateSet('quick','full','custom','persistence','events')][string]$Preset = 'quick',
    [ValidateSet('redis','postgres')][string]$Engine,
    [ValidateRange(1,499)][int]$Clients,
    [ValidateSet('high','low')][string]$Contention,
    [int]$Seed = 2026
)
. "$PSScriptRoot/compose.ps1"
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the experiment checkout.' }
Invoke-Compose build api redis
$flags = @('--preset', $Preset, '--seed', $Seed)
if ($Engine) { $flags += @('--engine', $Engine) }
if ($Clients) { $flags += @('--clients', $Clients) }
if ($Contention) { $flags += @('--contention', $Contention) }
Invoke-Compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_experiments @flags
