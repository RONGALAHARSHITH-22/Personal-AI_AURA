# Vendor minimal backend dependencies into resources/python/Lib/site-packages
param(
  [string]$TargetDir = "resources\python\Lib\site-packages",
  [string]$PythonExe = "python",
  [string]$PythonVersion = "3.12",
  [switch]$IncludeLocalStt
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $TargetDir)) {
  New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
}

# Clear PIP_USER and bypass pip.ini (e.g. install.user=yes) which conflicts with --target
$origPipUser = $env:PIP_USER
$origPipCfg = $env:PIP_CONFIG_FILE
Remove-Item Env:PIP_USER -ErrorAction SilentlyContinue
$env:PIP_USER = $null
$env:PIP_USER = "0"
$env:PIP_CONFIG_FILE = "NUL"

# Only minimal runtime dependencies (no heavy ML packages unless -IncludeLocalStt)
$CorePackages = @(
  "fastapi>=0.100.0",
  "uvicorn[standard]>=0.22.0",
  "pydantic>=2.0.0",
  "httpx>=0.24.0",
  "psutil>=5.9.0",
  "python-multipart>=0.0.9"
)

$SttOk = $false
try {
  Write-Host "Installing core win_amd64 Python $PythonVersion wheels into $TargetDir ..."
  & $PythonExe -m pip install --isolated --no-user --upgrade --target $TargetDir --platform win_amd64 --python-version $PythonVersion --only-binary=:all: @CorePackages
  if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
  }

  if ($IncludeLocalStt) {
    Write-Host "Including optional local offline STT package (faster-whisper)..."
    & $PythonExe -m pip install --isolated --no-user --upgrade --target $TargetDir --platform win_amd64 --python-version $PythonVersion --only-binary=:all: "faster-whisper>=1.0.0"
    if ($LASTEXITCODE -ne 0) {
      Write-Warning "Optional faster-whisper install failed (exit $LASTEXITCODE). Core runtime was installed cleanly; local STT remains optional."
    }
  }
} finally {
  if ($null -eq $origPipUser) { Remove-Item Env:PIP_USER -ErrorAction SilentlyContinue } else { $env:PIP_USER = $origPipUser }
  if ($null -eq $origPipCfg) { Remove-Item Env:PIP_CONFIG_FILE -ErrorAction SilentlyContinue } else { $env:PIP_CONFIG_FILE = $origPipCfg }
}

$BundledPython = Join-Path (Split-Path -Parent (Split-Path -Parent $TargetDir)) "python.exe"
if (-not (Test-Path $BundledPython)) {
  $BundledPython = "resources\python\python.exe"
}

if (Test-Path $BundledPython) {
  Write-Host "Verifying bundled core imports via $BundledPython ..."
  & $BundledPython -c "import fastapi, uvicorn, httpx, psutil; print('CORE_OK')"
  if ($LASTEXITCODE -ne 0) {
    Write-Error "Bundled Python core import verification failed."
    exit $LASTEXITCODE
  }
  if ($IncludeLocalStt) {
    Write-Host "Verifying optional local STT import (faster_whisper) ..."
    $sttOut = & $BundledPython -c "import faster_whisper; print('STT_OK')" 2>&1
    if ($LASTEXITCODE -eq 0) {
      Write-Host $sttOut
      $SttOk = $true
    } else {
      Write-Warning "Optional faster_whisper import failed (native DLL/ctranslate2/onnxruntime issue in embeddable Python?): $sttOut"
      Write-Warning "Core runtime is healthy (CORE_OK). Local STT remains disabled until a compatible wheel/runtime is provided."
    }
  }
} else {
  Write-Warning "Bundled runtime not found at $BundledPython — run scripts\fetch_python.ps1, then verify: resources\python\python.exe -c `"import fastapi, uvicorn, httpx, psutil; print('CORE_OK')`""
}
