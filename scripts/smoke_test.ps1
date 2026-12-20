$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$frontend = Join-Path $projectRoot 'frontend'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Project virtual environment not found: $python"
}
if (-not (Test-Path -LiteralPath (Join-Path $frontend 'node_modules'))) {
    throw 'Frontend dependencies are missing. Run npm install in the frontend folder first.'
}

Write-Host '=== Backend API, route, weather, and fog smoke check ===' -ForegroundColor Cyan
Push-Location $projectRoot
try {
    & $python (Join-Path $projectRoot 'scripts\smoke_test.py')
    if ($LASTEXITCODE -ne 0) { throw "Backend smoke check failed (exit $LASTEXITCODE)." }
} finally {
    Pop-Location
}

Write-Host "`n=== Frontend tests ===" -ForegroundColor Cyan
Push-Location $frontend
try {
    npm test
    if ($LASTEXITCODE -ne 0) { throw "Frontend tests failed (exit $LASTEXITCODE)." }

    Write-Host "`n=== Frontend production build ===" -ForegroundColor Cyan
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed (exit $LASTEXITCODE)." }
} finally {
    Pop-Location
}

Write-Host "`nALL SMOKE CHECKS PASSED" -ForegroundColor Green
