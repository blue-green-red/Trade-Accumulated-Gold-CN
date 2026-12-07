# Run by the user in a signed-in Windows desktop; saved automation stays unchanged.
param(
    [switch]$Plan,
    [switch]$SkipAnalysis,
    [ValidateRange(1,900)][int]$WaitSeconds = 180
)
$ErrorActionPreference = 'Stop'
$goldRepo = Split-Path -Parent $PSScriptRoot
$goldPython = Join-Path $goldRepo '.venv\Scripts\python.exe'
$goldArguments = @('-X','utf8','-m','monitor.desktop_restart','--wait-seconds',"$WaitSeconds")
if ($Plan) { $goldArguments += '--plan' }
if ($SkipAnalysis) { $goldArguments += '--skip-analysis' }
Push-Location -LiteralPath $goldRepo
try {
    & $goldPython @goldArguments
    if ($LASTEXITCODE -ne 0) { throw 'Desktop restart did not fully complete; inspect the message and logs above.' }
} finally {
    Pop-Location
}
