$ErrorActionPreference = "Stop"
$port = 8765
if ($env:LOADLAB_PORT) { $port = [int]$env:LOADLAB_PORT }

$pids = New-Object System.Collections.Generic.List[int]
netstat -ano | ForEach-Object {
    if ($_ -match ":$port\s+\S+\s+LISTENING\s+(\d+)$") {
        $pids.Add([int]$Matches[1])
    }
}

$unique = $pids | Select-Object -Unique
if (-not $unique) {
    Write-Host "Nothing is listening on port $port."
    exit 0
}

foreach ($procId in $unique) {
    Write-Host "Stopping process tree $procId (dashboard port $port)."
    & taskkill.exe /PID $procId /T /F
}

Write-Host "The dashboard process is gone. Prefer the Stop button or Ctrl+C in the start window when you want the run to finish its report first."
