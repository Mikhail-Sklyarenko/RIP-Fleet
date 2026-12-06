param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("A", "B", "C", "D", "E", "F", "G", "H", "I")]
    [string]$State,
    [string]$AgentRoot = "C:\CS2_Agent_PC02",
    [string]$Out = ""
)
$ErrorActionPreference = "Stop"
if (-not $Out) { $Out = Join-Path $PSScriptRoot "captures" }
$python = Join-Path $AgentRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Нет python: $python" }
& $python (Join-Path $PSScriptRoot "run_lobby_observe.py") --agent-root $AgentRoot --state $State --out $Out
exit $LASTEXITCODE
