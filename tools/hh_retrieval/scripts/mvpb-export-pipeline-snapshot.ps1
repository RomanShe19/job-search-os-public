param(
    [Parameter(Mandatory=$true)]
    [string]$InputCsv,

    [Parameter(Mandatory=$false)]
    [string]$OutputCsv = "$env:LOCALAPPDATA\JobSearchOS\hh_qualification\inputs\pipeline.csv"
)

$ErrorActionPreference = "Stop"

function ConvertFrom-Utf8Base64 {
    param(
        [Parameter(Mandatory=$true)]
        [string]$Value
    )

    return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Value))
}

$source = [IO.Path]::GetFullPath($InputCsv)
$target = [IO.Path]::GetFullPath($OutputCsv)

if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
    throw "Input Pipeline CSV does not exist."
}
$sourceItem = Get-Item -LiteralPath $source
$sourceLastWriteTimeUtc = $sourceItem.LastWriteTimeUtc

# Keep this script ASCII-only so Windows PowerShell 5.1 does not decode
# UTF-8 source text with the legacy system code page. Header values are
# reconstructed as UTF-8 at runtime instead.
$required = @(
    (ConvertFrom-Utf8Base64 'SUQg0L/QsNC60LXRgtCw'),
    (ConvertFrom-Utf8Base64 '0JrQvtC80L/QsNC90LjRjw=='),
    (ConvertFrom-Utf8Base64 '0JLQsNC60LDQvdGB0LjRjw=='),
    (ConvertFrom-Utf8Base64 '0KHRgdGL0LvQutCwINC90LAg0LLQsNC60LDQvdGB0LjRjg=='),
    (ConvertFrom-Utf8Base64 '0JPQvtGC0L7QstC90L7RgdGC0Yw='),
    (ConvertFrom-Utf8Base64 '0K3RgtCw0L8='),
    (ConvertFrom-Utf8Base64 '0JTQsNGC0LAg0L7RgtC60LvQuNC60LA='),
    (ConvertFrom-Utf8Base64 'T3Bwb3J0dW5pdHkgSUQ=')
)

# Pipeline CSV export is UTF-8. Windows PowerShell 5.1 otherwise uses the
# active ANSI code page here, which corrupts non-ASCII header names.
$rows = @(Import-Csv -LiteralPath $source -Encoding UTF8)
if ($rows.Count -gt 10000) {
    throw "Pipeline snapshot exceeds the MVP-B row limit."
}

$header = if ($rows.Count -gt 0) { @($rows[0].PSObject.Properties.Name) } else {
    $firstLine = Get-Content -LiteralPath $source -TotalCount 1 -Encoding UTF8
    if ([string]::IsNullOrWhiteSpace($firstLine)) { @() } else { @($firstLine -split ',') }
}
foreach ($column in $required) {
    if ($header -notcontains $column) {
        throw "Pipeline CSV is missing a required MVP-B column."
    }
}

$parent = Split-Path -Parent $target
New-Item -ItemType Directory -Force -Path $parent | Out-Null

$selected = foreach ($row in $rows) {
    $record = [ordered]@{}
    foreach ($column in $required) {
        $record[$column] = $row.PSObject.Properties[$column].Value
    }
    [PSCustomObject]$record
}

$selected | Export-Csv -LiteralPath $target -NoTypeInformation -Encoding UTF8
if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
    throw "Pipeline snapshot export did not create its target."
}
# Never make an old export appear fresh merely because it was copied now.
(Get-Item -LiteralPath $target).LastWriteTimeUtc = $sourceLastWriteTimeUtc
Write-Output $target
