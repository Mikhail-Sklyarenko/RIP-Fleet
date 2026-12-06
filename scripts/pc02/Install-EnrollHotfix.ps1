param(
    [string]$Target = "C:\CS2_Agent_PC02"
)
$ErrorActionPreference = "Stop"
$Source = Join-Path $PSScriptRoot "app"
if (-not (Test-Path -LiteralPath $Source)) { throw "В комплекте нет папки app." }
if (-not (Test-Path -LiteralPath $Target)) { throw "Нет каталога агента: $Target" }
$blocked = @(Get-ChildItem -LiteralPath $Source -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -in ".key", ".pem", ".yaml", ".yml", ".db", ".bin" -or $_.Name -eq "config.yaml" })
if ($blocked.Count -gt 0) { throw "В комплекте есть запрещённый файл. Установка остановлена." }
$stamp = Get-Date -Format "yyyyMMddTHHmmss"
$backup = Join-Path $Target ("backup-enroll-" + $stamp)
New-Item -ItemType Directory -Force -Path $backup | Out-Null
$names = @(
    "main.py",
    "modules\fleet_agent\host.py",
    "modules\fleet_agent\enroll_code.py"
)
$missing = @()
foreach ($rel in $names) {
    $path = Join-Path $Target $rel
    if (Test-Path -LiteralPath $path) {
        $dest = Join-Path $backup $rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $path -Destination $dest
    } else {
        $missing += $rel
    }
}
Set-Content -LiteralPath (Join-Path $backup "missing.txt") -Value ($missing -join "`r`n") -Encoding ascii
foreach ($rel in $names) {
    $from = Join-Path $Source ($rel -replace "\\", "/")
    if (-not (Test-Path -LiteralPath $from)) { $from = Join-Path $Source $rel }
    if (-not (Test-Path -LiteralPath $from)) { throw "В комплекте нет $rel" }
    $dest = Join-Path $Target $rel
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $from -Destination $dest -Force
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Enroll-PC02.ps1") -Destination (Join-Path $Target "Enroll-PC02.ps1") -Force
Write-Output "Исправление установлено: $Target"
Write-Output "Резервная копия кода: $backup"
Write-Output "data, config.yaml, сертификаты и журналы не изменялись."
exit 0
