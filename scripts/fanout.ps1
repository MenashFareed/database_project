param(
    [ValidateRange(1,1000)][int[]]$Watchers = @(100),
    [ValidateRange(1,100)][int]$Rate = 5,
    [ValidateRange(1,600)][int]$Seconds = 12,
    [ValidateRange(1,100)][int]$Repetitions = 1,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'fanout',
    [switch]$Verify
)
. "$PSScriptRoot/compose.ps1"
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the checkout.' }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
New-Item -ItemType Directory -Path $root | Out-Null
git diff HEAD --binary "--output=$root/source.patch"
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
Copy-Item -LiteralPath 'benchmarks/run_fanout.py','scripts/fanout.ps1' -Destination $root
$flags = @('--rate', $Rate, '--seconds', $Seconds, '--repetitions', $Repetitions, '--output', "$root/raw", '--watchers') + $Watchers
if ($Verify) { $flags += '--verify' }
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
Invoke-Compose build api redis
Invoke-Compose @compose build benchmark analysis
try {
    Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_fanout @flags
} finally {
    Invoke-Compose @compose run --rm --no-deps analysis python -m benchmarks.analyse_results --results $root
    Write-Host "Results: $root"
}
