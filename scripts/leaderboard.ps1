param(
    [ValidateRange(1,1000)][int]$Auctions = 250,
    [ValidateRange(1,1000)][int]$History = 40,
    [ValidateRange(1,64)][int]$Writers = 16,
    [ValidateRange(1,2000)][int]$WriteRate = 300,
    [ValidateRange(2,120)][int]$Seconds = 15,
    [ValidateRange(2,64)][int]$Readers = 16,
    [ValidateRange(1,2000)][int]$ReadRate = 160,
    [ValidateRange(1,20)][int]$Repetitions = 3,
    [ValidateSet('baseline','index_only','with_readers')][string[]]$Condition = @(),
    [int]$Seed = 2026,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'leaderboard'
)
. "$PSScriptRoot/compose.ps1"
if ($Writers -gt $Auctions -or ($Readers % 2)) { throw 'Use at most one writer per auction and an even reader count.' }
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the checkout.' }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
New-Item -ItemType Directory -Path $root | Out-Null
git diff HEAD --binary "--output=$root/source.patch"
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
Copy-Item -LiteralPath 'benchmarks/run_leaderboard.py','benchmarks/report_leaderboard.py','benchmarks/leaderboard.yml','scripts/leaderboard.ps1' -Destination $root
$flags = @('--auctions', $Auctions, '--history', $History, '--writers', $Writers, '--write-rate', $WriteRate, '--seconds', $Seconds,
    '--readers', $Readers, '--read-rate', $ReadRate, '--repetitions', $Repetitions, '--seed', $Seed, '--output', "$root/raw")
foreach ($selected in $Condition) { $flags += @('--condition', $selected) }
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
Invoke-Compose build api redis
Invoke-Compose @compose build benchmark
try {
    Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_leaderboard @flags
} finally {
    Write-Host "Results: $root"
}
