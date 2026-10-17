$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$destDir = Join-Path $root ".tools\k6"
New-Item -ItemType Directory -Force -Path $destDir | Out-Null

$zipName = "k6-v2.3.0-windows-amd64.zip"
$url = "https://github.com/grafana/k6/releases/download/v2.3.0/$zipName"
$expected = "112276d495e5741c968e2bc09ea6196099c1275bd6db9ee0875d173c7148ce43"
$zipPath = Join-Path $destDir $zipName

Write-Host "Downloading $url"
Invoke-WebRequest -Uri $url -OutFile $zipPath
$hash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToLower()
if ($hash -ne $expected) {
    Remove-Item -LiteralPath $zipPath -Force
    throw "SHA256 mismatch for $zipName. Expected $expected and got $hash. The download was deleted."
}

$extract = Join-Path $destDir "extract"
if (Test-Path $extract) { Remove-Item -LiteralPath $extract -Recurse -Force }
Expand-Archive -LiteralPath $zipPath -DestinationPath $extract -Force
$exe = Get-ChildItem -LiteralPath $extract -Filter "k6.exe" -Recurse | Select-Object -First 1
if (-not $exe) { throw "The archive did not contain k6.exe." }
Copy-Item -LiteralPath $exe.FullName -Destination (Join-Path $destDir "k6.exe") -Force
Remove-Item -LiteralPath $extract -Recurse -Force

& (Join-Path $destDir "k6.exe") version
Write-Host "k6 is ready at $destDir\k6.exe"
