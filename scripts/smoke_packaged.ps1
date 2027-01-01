# Packaging smoke check: verifies dist, icon, NSIS script, bundled Python imports,
# optional live backend boot (/api/health == 200), and release installer .exe.
param(
  [switch]$BootBackend,
  [switch]$Strict
)

$ErrorActionPreference = "Continue"
$passed = 0
$failed = 0

function Check-Item([string]$Label, [bool]$Ok, [string]$Note = "") {
  if ($Ok) {
    Write-Host "[PASS] $Label $Note" -ForegroundColor Green
    $script:passed += 1
  } else {
    Write-Host "[FAIL] $Label $Note" -ForegroundColor Yellow
    $script:failed += 1
  }
}

Check-Item "dist/index.html" (Test-Path "dist\index.html")
Check-Item "build/icon.ico" (Test-Path "build\icon.ico")
Check-Item "build/installer.nsh" (Test-Path "build\installer.nsh")
Check-Item "electron-builder.yml" (Test-Path "electron-builder.yml")
Check-Item "backend/eval_data.json" (Test-Path "backend\eval_data.json")
Check-Item "resources/python/python.exe" (Test-Path "resources\python\python.exe") "(run scripts\fetch_python.ps1 if missing)"

if (Test-Path "resources\python\python.exe") {
  $pyVer = & "resources\python\python.exe" --version 2>&1
  Check-Item "Bundled Python version" ($LASTEXITCODE -eq 0) "$pyVer"

  $imp = & "resources\python\python.exe" -c "import fastapi, uvicorn, httpx, psutil; print('CORE_OK')" 2>&1
  Check-Item "Bundled Python core imports" ($LASTEXITCODE -eq 0 -and "$imp" -match "CORE_OK") "$imp"

  $sttImp = & "resources\python\python.exe" -c "import faster_whisper; print('STT_OK')" 2>&1
  if ($LASTEXITCODE -eq 0) {
    Write-Host "[INFO] Optional Local STT import: $sttImp" -ForegroundColor Cyan
  } else {
    Write-Host "[INFO] Optional Local STT not installed (expected unless -IncludeLocalStt used)" -ForegroundColor DarkGray
  }

  if ($BootBackend) {
    $backendDir = if (Test-Path "resources\backend\main.py") { (Resolve-Path "resources\backend").Path } else { (Resolve-Path "backend").Path }
    $tmpData = Join-Path $env:TEMP ("aura-smoke-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmpData | Out-Null

    # Pick an ephemeral free localhost port
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = ($listener.LocalEndpoint).Port
    $listener.Stop()

    $tokBytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($tokBytes)
    $token = ([BitConverter]::ToString($tokBytes)).Replace("-", "").ToLowerInvariant()

    $oldData = $env:AURA_DATA_DIR
    $oldTok = $env:AURA_SESSION_TOKEN
    $oldPkg = $env:AURA_PACKAGED
    $env:AURA_DATA_DIR = $tmpData
    $env:AURA_SESSION_TOKEN = $token
    $env:AURA_PACKAGED = "1"

    $proc = $null
    try {
      $proc = Start-Process -FilePath (Resolve-Path "resources\python\python.exe").Path `
        -ArgumentList @("-m", "uvicorn", "main:app", "--app-dir", "`"$backendDir`"", "--host", "127.0.0.1", "--port", "$port") `
        -WorkingDirectory $backendDir `
        -WindowStyle Hidden `
        -PassThru

      $healthy = $false
      $statusText = "timeout"
      $deadline = (Get-Date).AddSeconds(15)
      while ((Get-Date) -lt $deadline) {
        if ($proc.HasExited) {
          $statusText = "exited early (code $($proc.ExitCode))"
          break
        }
        try {
          $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$port/api/health" -UseBasicParsing -TimeoutSec 2
          if ($resp.StatusCode -eq 200) {
            $healthy = $true
            $statusText = "HTTP 200 on port $port"
            break
          }
        } catch {
          Start-Sleep -Milliseconds 300
        }
      }
      Check-Item "Bundled backend /api/health boot" $healthy "($statusText)"
    } finally {
      if ($proc -and -not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
      }
      if ($null -eq $oldData) { Remove-Item Env:AURA_DATA_DIR -ErrorAction SilentlyContinue } else { $env:AURA_DATA_DIR = $oldData }
      if ($null -eq $oldTok) { Remove-Item Env:AURA_SESSION_TOKEN -ErrorAction SilentlyContinue } else { $env:AURA_SESSION_TOKEN = $oldTok }
      if ($null -eq $oldPkg) { Remove-Item Env:AURA_PACKAGED -ErrorAction SilentlyContinue } else { $env:AURA_PACKAGED = $oldPkg }
      Remove-Item -Recurse -Force $tmpData -ErrorAction SilentlyContinue
    }
  }
}

if (Test-Path "release") {
  $exes = Get-ChildItem "release" -Filter "AURA-*.exe" -ErrorAction SilentlyContinue
  if ($exes -and $exes.Count -gt 0) {
    $summary = ($exes | ForEach-Object { "{0} ({1:N1} MB)" -f $_.Name, ($_.Length / 1MB) }) -join ", "
    Check-Item "Installer .exe" $true $summary
  } else {
    Check-Item "release/AURA-*.exe" $false "(no matching exe in release/)"
  }
} else {
  Check-Item "release/AURA-*.exe" $false "(run npm run dist after fetch_python + install_deps)"
}

Write-Host ""
Write-Host "Smoke summary: $passed passed, $failed failed."
if ($Strict -and $failed -gt 0) {
  exit 1
}
exit 0
