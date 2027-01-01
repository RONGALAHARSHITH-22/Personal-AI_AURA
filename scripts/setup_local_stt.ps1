# Guided Local Offline STT setup for AURA (faster-whisper + optional model download)
# Fixes PIP_USER / pip.ini conflicts and installs into resources\python (or a custom sidecar target).
param(
  [ValidateSet("tiny", "base", "small", "medium")]
  [string]$ModelSize = "base",
  [string]$TargetDir = "resources\python\Lib\site-packages",
  [string]$ModelsDir = "$env:APPDATA\AURA\stt_models",
  [string]$PipPythonExe = "python",
  [string]$RuntimePythonExe = "resources\python\python.exe",
  [string]$PythonVersion = "3.12",
  [switch]$FetchModel
)

$ErrorActionPreference = "Stop"

# Ensure target site-packages exists before pip --target
if (-not (Test-Path $TargetDir)) {
  New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
}

# Clear PIP_USER and bypass pip.ini (e.g. install.user=yes) which conflicts with --target
$origPipUser = $env:PIP_USER
$origPipCfg = $env:PIP_CONFIG_FILE
Remove-Item Env:PIP_USER -ErrorAction SilentlyContinue
$env:PIP_USER = "0"
$env:PIP_CONFIG_FILE = "NUL"

try {
  Write-Host "Installing faster-whisper (win_amd64 / Python $PythonVersion wheels) into $TargetDir ..."
  & $PipPythonExe -m pip install --isolated --no-user --upgrade --target $TargetDir --platform win_amd64 --python-version $PythonVersion --only-binary=:all: "faster-whisper>=1.0.0"
  if ($LASTEXITCODE -ne 0) {
    Write-Warning "faster-whisper install failed (exit $LASTEXITCODE)."
    Write-Warning "Remediation: ensure internet access and try a dev venv or verify Microsoft Visual C++ Redistributable (x64) is installed."
    exit $LASTEXITCODE
  }
} finally {
  if ($null -eq $origPipUser) { Remove-Item Env:PIP_USER -ErrorAction SilentlyContinue } else { $env:PIP_USER = $origPipUser }
  if ($null -eq $origPipCfg) { Remove-Item Env:PIP_CONFIG_FILE -ErrorAction SilentlyContinue } else { $env:PIP_CONFIG_FILE = $origPipCfg }
}

if (-not (Test-Path $RuntimePythonExe)) {
  Write-Warning "Runtime Python not found at $RuntimePythonExe — run scripts\fetch_python.ps1 first, then re-verify import."
  exit 0
}

Write-Host "Verifying faster_whisper import via $RuntimePythonExe ..."
$imp = & $RuntimePythonExe -c "import faster_whisper; print('STT_OK')" 2>&1
if ($LASTEXITCODE -ne 0 -or "$imp" -notmatch "STT_OK") {
  Write-Warning "faster_whisper installed, but import failed in ${RuntimePythonExe}: $imp"
  Write-Warning "Remediation: install Visual C++ Redistributable x64 (for ctranslate2/onnxruntime DLLs) or use a full Python venv sidecar."
  exit 1
}
Write-Host "STT_OK — faster_whisper is ready in $RuntimePythonExe" -ForegroundColor Green

if ($FetchModel) {
  $OutDir = Join-Path $ModelsDir "faster-whisper-$ModelSize"
  New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
  Write-Host "Downloading faster-whisper '$ModelSize' model into $OutDir ..."
  & $RuntimePythonExe -c "from faster_whisper.utils import download_model; import sys; p = download_model(sys.argv[1], output_dir=sys.argv[2]); print('MODEL_READY:', p)" $ModelSize $OutDir
  if ($LASTEXITCODE -ne 0) {
    Write-Error "Model download failed (exit $LASTEXITCODE)."
    exit $LASTEXITCODE
  }
  Write-Host "Local STT model '$ModelSize' ready at $OutDir" -ForegroundColor Green
} else {
  Write-Host "Tip: re-run with -FetchModel to download '$ModelSize' into $ModelsDir\faster-whisper-$ModelSize, or click 'Fetch model' in Settings -> Voice."
}
