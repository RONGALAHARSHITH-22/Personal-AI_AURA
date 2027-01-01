# User-consented local STT model download script (faster-whisper multilingual)
param(
  [ValidateSet("tiny", "base", "small", "medium")]
  [string]$ModelSize = "base",
  [string]$TargetDir = "$env:APPDATA\AURA\stt_models",
  [string]$PythonExe = "backend\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"
$OutDir = Join-Path $TargetDir "faster-whisper-$ModelSize"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

Write-Host "Downloading faster-whisper '$ModelSize' model into $OutDir ..."
& $PythonExe -c "from faster_whisper.utils import download_model; import sys; p = download_model(sys.argv[1], output_dir=sys.argv[2]); print('READY:', p)" $ModelSize $OutDir
if ($LASTEXITCODE -ne 0) {
  Write-Error "Download failed. Ensure faster-whisper is installed (scripts\install_deps.ps1 -IncludeLocalStt)."
  exit $LASTEXITCODE
}
Write-Host "Model '$ModelSize' ready at $OutDir"
