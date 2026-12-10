[CmdletBinding()]
param([string]$TargetHead)
$ErrorActionPreference = "Continue"
python -m resume_adaptation.issue130_legacy_verify
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
