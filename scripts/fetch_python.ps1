# Fetch official relocatable Windows embeddable Python into resources/python/
param(
  [string]$Version = "3.12.8",
  [string]$TargetDir = "resources\python"
)

$ErrorActionPreference = "Stop"
$ZipName = "python-$Version-embed-amd64.zip"
$Url = "https://www.python.org/ftp/python/$Version/$ZipName"
$TmpZip = Join-Path $env:TEMP $ZipName

Write-Host "Downloading $Url ..."
Invoke-WebRequest -Uri $Url -OutFile $TmpZip -UseBasicParsing

if (Test-Path $TargetDir) {
  Remove-Item -Recurse -Force $TargetDir
}
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

Expand-Archive -Path $TmpZip -DestinationPath $TargetDir -Force
Remove-Item -Force $TmpZip

# Enable site-packages in the embeddable ._pth file so vendored packages load cleanly
$PthFile = Get-ChildItem -Path $TargetDir -Filter "python*._pth" | Select-Object -First 1
if ($PthFile) {
  $Lines = Get-Content $PthFile.FullName | ForEach-Object {
    if ($_ -eq "#import site") { "import site" } else { $_ }
  }
  $Lines += "Lib\site-packages"
  Set-Content -Path $PthFile.FullName -Value $Lines -Encoding ASCII
}

New-Item -ItemType Directory -Force -Path (Join-Path $TargetDir "Lib\site-packages") | Out-Null
Write-Host "Relocatable Python $Version ready at $TargetDir"
