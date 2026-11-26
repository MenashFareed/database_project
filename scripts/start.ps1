param([switch]$Tools)
. "$PSScriptRoot/compose.ps1"

$profiles = @()
if ($Tools) { $profiles = @('--profile', 'tools') }
Invoke-Compose @profiles up --build -d --wait --wait-timeout 180
Invoke-Compose ps
Write-Host 'Default app URL http://localhost:8080 and Swagger http://localhost:8000/docs'
Write-Host 'Use demo_admin to create auctions or bidder_001 and bidder_002 for bidding. No password is required for local demo login.'
