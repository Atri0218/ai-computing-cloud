param(
    [int]$BackendPort = 8000,
    [int]$McpPort = 8010,
    [int]$FrontendPort = 5173,
    [switch]$WithFrontend
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$logDir = Join-Path $projectRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Test-Port([int]$Port) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        return $client.ConnectAsync("127.0.0.1", $Port).Wait(300)
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python venv not found: $python. Run uv sync in the project root first."
}

if (-not (Test-Port $BackendPort)) {
    Start-Process -WindowStyle Hidden `
        -FilePath $python `
        -WorkingDirectory $projectRoot `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$BackendPort") `
        -RedirectStandardOutput (Join-Path $logDir "backend.out.log") `
        -RedirectStandardError (Join-Path $logDir "backend.err.log")
    Write-Host "Started FastAPI on port $BackendPort"
} else {
    Write-Host "FastAPI is already running on port $BackendPort"
}

if (-not (Test-Port $McpPort)) {
    $env:MCP_BACKEND_BASE_URL = "http://127.0.0.1:$BackendPort/api/v1"
    Start-Process -WindowStyle Hidden `
        -FilePath $python `
        -WorkingDirectory $projectRoot `
        -ArgumentList @("-m", "mcp_server.main") `
        -RedirectStandardOutput (Join-Path $logDir "mcp.out.log") `
        -RedirectStandardError (Join-Path $logDir "mcp.err.log")
    Write-Host "Started MCP Server on port $McpPort"
} else {
    Write-Host "MCP Server is already running on port $McpPort"
}

if ($WithFrontend -and -not (Test-Port $FrontendPort)) {
    $frontendRoot = Join-Path $projectRoot "frontend"
    $env:VITE_PROXY_TARGET = "http://127.0.0.1:$BackendPort"
    Start-Process -WindowStyle Hidden `
        -FilePath "npm.cmd" `
        -WorkingDirectory $frontendRoot `
        -ArgumentList @("run", "dev", "--", "--port", "$FrontendPort") `
        -RedirectStandardOutput (Join-Path $logDir "frontend.out.log") `
        -RedirectStandardError (Join-Path $logDir "frontend.err.log")
    Write-Host "Started frontend on port $FrontendPort"
} elseif ($WithFrontend) {
    Write-Host "Frontend is already running on port $FrontendPort"
}

$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$BackendPort/healthz" -TimeoutSec 2
        if ((Test-Port $McpPort) -and (-not $WithFrontend -or (Test-Port $FrontendPort))) {
            Write-Host "Agent stack ready: FastAPI=$BackendPort, MCP=$McpPort, Frontend=$FrontendPort"
            exit 0
        }
    } catch {
        Start-Sleep -Milliseconds 500
    }
}

throw "Agent stack was not ready within 30 seconds. Check logs\backend.err.log and logs\mcp.err.log"
