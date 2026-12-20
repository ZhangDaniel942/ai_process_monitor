; NSIS installer for AI Process Monitor on Windows 10/11 x64.
;
; Per-user installation (RequestExecutionLevel user): no UAC elevation and no
; machine-wide files are written.  The default location is:
;   %LOCALAPPDATA%\Programs\AI Process Monitor
;
; Pass /DAPP_VERSION=<version> when compiling from package_release.ps1.
; The uninstaller removes the application and shortcuts only; the history
; database, configuration backups and user configuration files are kept.

Unicode True
RequestExecutionLevel user
SetCompressor /SOLID lzma

!include "MUI2.nsh"
!include "FileFunc.nsh"

!ifndef APP_VERSION
  !define APP_VERSION "0.0.0"
!endif
!ifndef SOURCE_DIR
  !define SOURCE_DIR "dist\windows\AI Process Monitor"
!endif
!ifndef OUT_FILE
  !define OUT_FILE "dist\release\AI-Process-Monitor-v${APP_VERSION}-Windows-x64-setup.exe"
!endif

!define APP_NAME "AI Process Monitor"
!define APP_EXE "AI Process Monitor.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AIProcessMonitor"
!define APP_REG_KEY "Software\AIProcessMonitor"

Name "${APP_NAME}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\AI Process Monitor"
InstallDirRegKey HKCU "${APP_REG_KEY}" "InstallDir"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch AI Process Monitor"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function .onInit
  SetShellVarContext current
FunctionEnd

Function un.onInit
  SetShellVarContext current
FunctionEnd

Section "AI Process Monitor (required)" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "${SOURCE_DIR}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateDirectory "$SMPROGRAMS\AI Process Monitor"
  CreateShortCut "$SMPROGRAMS\AI Process Monitor\AI Process Monitor.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortCut "$SMPROGRAMS\AI Process Monitor\Uninstall AI Process Monitor.lnk" "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "${APP_REG_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${APP_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" "$0"
SectionEnd

Section "Desktop shortcut" SecDesktop
  CreateShortCut "$DESKTOP\AI Process Monitor.lnk" "$INSTDIR\${APP_EXE}"
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} "Install AI Process Monitor for the current user. No administrator rights are required."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} "Create an optional shortcut on the desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  Delete "$SMPROGRAMS\AI Process Monitor\AI Process Monitor.lnk"
  Delete "$SMPROGRAMS\AI Process Monitor\Uninstall AI Process Monitor.lnk"
  RMDir "$SMPROGRAMS\AI Process Monitor"
  Delete "$DESKTOP\AI Process Monitor.lnk"

  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "${APP_REG_KEY}"

  ; Remove only the application directory.  %LOCALAPPDATA%\AIProcessMonitor
  ; (history database + configuration backups) and all user configuration
  ; files are intentionally preserved across upgrades and uninstalls.
  Delete "$INSTDIR\Uninstall.exe"
  RMDir /r "$INSTDIR"
SectionEnd
