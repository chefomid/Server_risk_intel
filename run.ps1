param(
  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$RiskArgs
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
  python -m venv .venv
  & $python -m pip install --upgrade pip
  & $python -m pip install -e .
}

if (-not $RiskArgs -or $RiskArgs.Count -eq 0) {
  $RiskArgs = @("serve")
}

if (-not $env:RISK_INTEL_HOST) {
  $env:RISK_INTEL_HOST = "0.0.0.0"
}

& $python -m risk_intel @RiskArgs
