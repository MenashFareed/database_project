param(
    [ValidateSet('quick','full','custom','persistence','events','durability')][string]$Preset = 'quick',
    [ValidateSet('redis','postgres')][string]$Engine,
    [ValidateRange(1,1000)][int]$Clients,
    [ValidateRange(1,1000)][int[]]$ClientLevels,
    [ValidateRange(1,1000)][int]$Auctions,
    [ValidateSet('high','low')][string[]]$Contention,
    [ValidateSet('steady','burst')][string]$Traffic,
    [ValidateRange(1,1000)][int]$Repetitions,
    [ValidateRange(0,86400)][double]$Warmup,
    [ValidateRange(0.1,86400)][double]$Duration,
    [ValidateSet('none','rdb','aof_everysec','aof_always')][string]$Persistence,
    [int]$Seed = 2026,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'laptop',
    [string]$MachineNotes = '',
    [ValidateRange(0.1,86400000)][double]$P95LimitMs = 250,
    [ValidateRange(1,16)][int]$Workers = 1,
    [switch]$MatchedBudget,
    [switch]$Plan
)
. "$PSScriptRoot/compose.ps1"
if ($Clients -and $ClientLevels) { throw 'Choose Clients or ClientLevels, not both.' }
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the experiment checkout.' }
$flags = @('--preset', $Preset, '--seed', $Seed, '--workers', $Workers)
if ($MatchedBudget) { $flags += '--matched-budget' }
if ($Engine) { $flags += @('--engine', $Engine) }
if ($Clients) { $flags += @('--clients', $Clients) }
if ($ClientLevels) { $flags += @('--client-levels') + $ClientLevels }
if ($Auctions) { $flags += @('--auctions', $Auctions) }
if ($Traffic) { $flags += @('--traffic', $Traffic) }
if ($Persistence) { $flags += @('--persistence', $Persistence) }
if ($Repetitions) { $flags += @('--repetitions', $Repetitions) }
if ($PSBoundParameters.ContainsKey('Warmup')) { $flags += @('--warmup', $Warmup.ToString([cultureinfo]::InvariantCulture)) }
if ($PSBoundParameters.ContainsKey('Duration')) { $flags += @('--duration', $Duration.ToString([cultureinfo]::InvariantCulture)) }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$resultRoot = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
$flags += @('--output', "$resultRoot/raw")
$analysisFlags = @('--results', $resultRoot, '--p95-limit-ms', $P95LimitMs.ToString([cultureinfo]::InvariantCulture))
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
$targets = @('')
if ($Contention) { $targets = $Contention | Select-Object -Unique }
if ($Plan) {
    foreach ($target in $targets) {
        $trialFlags = @($flags)
        if ($target) { $trialFlags += @('--contention', $target) }
        Write-Output "python -m benchmarks.run_experiments $($trialFlags -join ' ')"
    }
    Write-Output "Automatic analysis: python -m benchmarks.analyse_results $($analysisFlags -join ' ')"
    return
}
New-Item -ItemType Directory -Path $resultRoot -ErrorAction Stop | Out-Null
$metadata = [ordered]@{
    created_at = [DateTime]::UtcNow.ToString('o')
    git_commit = $commit
    machine = [Environment]::MachineName
    os = [Environment]::OSVersion.VersionString
    cpu = $env:PROCESSOR_IDENTIFIER
    host_logical_processors = [Environment]::ProcessorCount
    machine_notes = $MachineNotes
    parameters = $PSBoundParameters
    generator_workers = $Workers
    p95_limit_ms = $P95LimitMs
    result_root = $resultRoot
    status = 'preparing'
}
$utf8 = New-Object System.Text.UTF8Encoding($false)
function Save-Metadata {
    [IO.File]::WriteAllText((Join-Path (Get-Location) "$resultRoot/suite.json"), ($metadata | ConvertTo-Json -Depth 8), $utf8)
}
Save-Metadata
# Keep the exact tracked changes alongside the commit, including an uncommitted harness.
$diff = git diff HEAD --binary
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
[IO.File]::WriteAllText((Join-Path (Get-Location) "$resultRoot/source.patch"), (($diff -join "`n") + "`n"), $utf8)
git ls-files --others --exclude-standard | Set-Content "$resultRoot/untracked-files.txt"
if ($Workers -gt 1) {
    Copy-Item -LiteralPath 'benchmarks/locust_workers.py','benchmarks/leaderboard.yml' -Destination $resultRoot
}
$failures = @()
try {
    Invoke-Compose build api redis
    Invoke-Compose @compose build benchmark analysis
    $metadata.status = 'running'
    Save-Metadata
    foreach ($target in $targets) {
        $trialFlags = @($flags)
        if ($target) { $trialFlags += @('--contention', $target) }
        try {
            Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_experiments @trialFlags
        } catch {
            $failures += "Workload '$target': $_"
            Write-Warning $failures[-1]
        }
    }
    # The analyzer records exclusions; a failed trial must not hide completed trials.
    Invoke-Compose @compose run --rm --no-deps analysis python -m benchmarks.analyse_results @analysisFlags
    $metadata.status = if ($failures.Count) { 'completed_with_failures' } else { 'completed' }
} catch {
    $metadata.status = 'failed'
    $failures += "$_"
} finally {
    $metadata.failures = $failures
    $metadata.finished_at = [DateTime]::UtcNow.ToString('o')
    Save-Metadata
    Write-Host "Results: $resultRoot"
}
if ($failures.Count) { throw ($failures -join "`n") }
