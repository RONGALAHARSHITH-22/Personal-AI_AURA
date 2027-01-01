; Custom NSIS hooks for dual Start Menu shortcuts (Normal + Administrator)
; Keeps the executable manifest asInvoker so default launch stays non-elevated.

!macro customInstall
  CreateShortcut "$SMPROGRAMS\AURA (Administrator).lnk" "$INSTDIR\AURA.exe" "" "$INSTDIR\AURA.exe" 0 SW_SHOWNORMAL
  ; Set the Windows shell link SLDF_RUNAS_USER flag (byte 0x15 |= 0x20) without changing the exe manifest
  nsExec::ExecToLog `powershell -NoProfile -NonInteractive -Command "$$p = '$SMPROGRAMS\AURA (Administrator).lnk'; if (Test-Path -LiteralPath $$p) { $$b = [System.IO.File]::ReadAllBytes($$p); $$b[0x15] = $$b[0x15] -bor 0x20; [System.IO.File]::WriteAllBytes($$p, $$b) }"`
!macroend

!macro customUnInstall
  Delete "$SMPROGRAMS\AURA (Administrator).lnk"
!macroend
