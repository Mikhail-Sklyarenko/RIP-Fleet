param(
    [string]$Target = "C:\CS2_Agent_PC02",
    [string]$Backup = ""
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Target)) { throw "Нет каталога агента: $Target" }
if (-not $Backup) {
    $latest = Get-ChildItem -LiteralPath $Target -Directory -Filter "backup-enroll-*" |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw "Резервная копия исправления не найдена." }
    $Backup = $latest.FullName
}
$names = @(
    "main.py",
    "modules\fleet_agent\host.py",
    "modules\fleet_agent\enroll_code.py"
)
$missing = @()
$marker = Join-Path $Backup "missing.txt"
if (Test-Path -LiteralPath $marker) {
    $missing = @(Get-Content -LiteralPath $marker | Where-Object { $_ })
}
foreach ($rel in $names) {
    $dest = Join-Path $Target $rel
    if ($missing -contains $rel) {
        if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Force }
        continue
    }
    $src = Join-Path $Backup $rel
    if (-not (Test-Path -LiteralPath $src)) { throw "В копии нет $rel" }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $src -Destination $dest -Force
}
$script = Join-Path $Target "Enroll-PC02.ps1"
if (Test-Path -LiteralPath $script) { Remove-Item -LiteralPath $script -Force }
Write-Output "Код регистрации возвращён из $Backup"
Write-Output "data, config.yaml, сертификаты и журналы не изменялись."
exit 0
