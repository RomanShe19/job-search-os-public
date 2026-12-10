[CmdletBinding()]
param([string]$TargetHead)
$ErrorActionPreference = "Continue"
python -m resume_adaptation.issue130_opp0119_live --recover-only
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
