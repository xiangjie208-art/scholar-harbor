$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $projectRoot

if (-not (Test-Path -LiteralPath ".env")) {
    Copy-Item -LiteralPath ".env.example" -Destination ".env"
    Write-Host "Created .env. Fill in API keys after installation." -ForegroundColor Yellow
}

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    python -m venv .venv
}

& ".venv\Scripts\python.exe" -m pip install --upgrade pip
& ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
npm ci --ignore-scripts --no-audit --no-fund
npm run build

Write-Host "Installation complete. Fill in the three API keys in .env, then double-click '启动 Scholar Harbor.cmd'." -ForegroundColor Green
