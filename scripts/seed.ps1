param(
    [ValidateSet('demo', 'benchmark')][string]$Profile = 'demo',
    [int]$Seed = 2026,
    [string]$Dataset = 'default'
)
. "$PSScriptRoot/compose.ps1"
Invoke-Compose run --rm init python -m database.seed --profile $Profile --seed $Seed --dataset $Dataset
