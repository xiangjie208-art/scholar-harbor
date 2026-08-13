param(
    [switch]$SkipBrowser
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $projectRoot

function Open-ScholarHarborPage {
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = "http://localhost:3000"
    $startInfo.UseShellExecute = $true
    [System.Diagnostics.Process]::Start($startInfo) | Out-Null
}

function Get-ListeningProcess([int]$Port) {
    $connection = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $connection) { return $null }
    return Get-Process -Id $connection.OwningProcess -ErrorAction SilentlyContinue
}

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    throw "Not installed. Run .\setup.ps1 first."
}
if (-not (Test-Path -LiteralPath ".env")) {
    throw "Missing .env. Copy .env.example and fill in API keys."
}

if (Test-Path -LiteralPath "data\running.json") {
    $alreadyRunning = $false
    try {
        $health = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 2
        $site = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:3000" -TimeoutSec 2
        if ($health.StatusCode -eq 200 -and $site.StatusCode -eq 200) {
            $alreadyRunning = $true
        }
    } catch {}
    if ($alreadyRunning) {
        if (-not $SkipBrowser) {
            try {
                Open-ScholarHarborPage
            } catch {
                Write-Warning "The web page is ready, but Windows could not open the browser automatically: $($_.Exception.Message)"
            }
        }
        Write-Host "Scholar Harbor is already running at http://localhost:3000" -ForegroundColor Green
        exit 0
    }
    & (Join-Path $projectRoot "stop.ps1")
}

New-Item -ItemType Directory -Path "data" -Force | Out-Null
if (-not (Test-Path -LiteralPath "dist\server\index.js")) {
    npm run build
}
$api = Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList @("-m", "scholar_harbor.main") -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput "data\api.out.log" -RedirectStandardError "data\api.err.log" -PassThru
$web = Start-Process -FilePath "npm.cmd" -ArgumentList @("run", "start") -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput "data\web.out.log" -RedirectStandardError "data\web.err.log" -PassThru
$ready = $false
for ($attempt = 0; $attempt -lt 45; $attempt++) {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 2
        $site = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:3000" -TimeoutSec 2
        if ($response.StatusCode -eq 200 -and $site.StatusCode -eq 200) { $ready = $true; break }
    } catch {}
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    throw "Scholar Harbor did not start. See data\api.err.log and data\web.err.log"
}

$apiOwner = Get-ListeningProcess -Port 8765
$webOwner = Get-ListeningProcess -Port 3000
if (-not $apiOwner -or -not $webOwner) {
    throw "Scholar Harbor started, but its listening processes could not be identified."
}
$state = @{
    api = @{ id = $apiOwner.Id; started = $apiOwner.StartTime.ToUniversalTime().ToString("O") }
    web = @{ id = $webOwner.Id; started = $webOwner.StartTime.ToUniversalTime().ToString("O") }
}
Set-Content -LiteralPath "data\running.json" -Value (ConvertTo-Json $state) -Encoding UTF8

if (-not $SkipBrowser) {
    try {
        Open-ScholarHarborPage
    } catch {
        Write-Warning "Scholar Harbor started, but Windows could not open the browser automatically: $($_.Exception.Message)"
    }
}
Write-Host "Scholar Harbor is running at http://localhost:3000" -ForegroundColor Green
Write-Host "Run .\stop.ps1 to stop it."
