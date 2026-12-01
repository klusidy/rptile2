#
# Builds the frontend SPA and stages it into board-service/static/, where
# main.py's StaticFiles mount serves it from and installer.py's install()
# pushes it from - separate from `npm run dev` (the actual day-to-day
# local dev loop, see vite.config.js's server.proxy), this is purely the
# deploy-time/production path.
#
# Usage: powershell -File build_and_stage.ps1
#

$ErrorActionPreference = "Stop"

$RepoRoot = $PSScriptRoot
$DistDir = Join-Path $RepoRoot "dist"
$StaticDir = Join-Path (Split-Path $RepoRoot -Parent) "board-service\static"

Write-Host "=== Building frontend (npm run build) ==="
Push-Location $RepoRoot
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}

if (-not (Test-Path $DistDir)) { throw "Build did not produce $DistDir" }

Write-Host "=== Staging into $StaticDir ==="
if (Test-Path $StaticDir) { Remove-Item -Recurse -Force $StaticDir }
New-Item -ItemType Directory -Force -Path $StaticDir | Out-Null
Copy-Item -Recurse -Force "$DistDir\*" $StaticDir

Write-Host "=== Staged: $StaticDir ==="
