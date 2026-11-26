param(
    [ValidateSet('viewer','archive','backlog','postgres','redis','full')][string]$Scenario = 'viewer',
    [ValidateSet('streams','pubsub')][string]$EventMode,
    [ValidateSet('none','rdb','aof_everysec','aof_always')][string]$Persistence
)
. "$PSScriptRoot/compose.ps1"
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the experiment checkout.' }
Invoke-Compose build api redis
$flags = @('--scenario', $Scenario)
if ($EventMode) { $flags += @('--event-mode', $EventMode) }
if ($Persistence) { $flags += @('--persistence', $Persistence) }
Invoke-Compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_reliability_tests @flags
