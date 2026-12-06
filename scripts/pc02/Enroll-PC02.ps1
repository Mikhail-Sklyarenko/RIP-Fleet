param(
    [string]$Target = "C:\CS2_Agent_PC02"
)
$ErrorActionPreference = "Stop"
$python = $null
foreach ($rel in @(".venv\Scripts\python.exe", "venv\Scripts\python.exe", "python.exe")) {
    $path = Join-Path $Target $rel
    if (Test-Path -LiteralPath $path) { $python = $path; break }
}
if (-not $python) {
    Write-Output "Python: не найден"
    exit 2
}
Write-Output "Python: найден"
Set-Location -LiteralPath $Target
& $python -c "from modules.fleet_agent.enroll_code import main_check; raise SystemExit(main_check())"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $python .\main.py --fleet-enroll-clipboard
if ($LASTEXITCODE -eq 0) {
    Write-Output "Регистрация: выполнена"
    exit 0
}
Write-Output "Регистрация: отклонена"
exit $LASTEXITCODE
