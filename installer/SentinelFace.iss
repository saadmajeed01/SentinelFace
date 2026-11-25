; SentinelFace - Windows installer script (Inno Setup).
;
; Prerequisites:
;   - dist\SentinelFace.exe  (PyInstaller onefile build, produced by build.ps1)
;   - models\*.onnx          (YuNet + SFace, listed in config.MODEL_URLS)
;
; Build:
;   powershell -ExecutionPolicy Bypass -File .\build.ps1   # first
;   & "C:\Program Files\Inno Setup 7\ISCC.exe" installer\SentinelFace.iss
;
; Output: Output\SentinelFace_Setup.exe  (the user-facing installer file)
;
; Requirements: Windows 8.1+ (recommended 10+), ~50 MB free disk, admin not
; required for per-user installs. Internet not required (models are bundled).

[Setup]
; Stable AppId so uninstall data is preserved across reinstalls
AppId=SentinelFace
AppName=SentinelFace
AppVersion=2.0.0
AppPublisher=SentinelFace
AppContact=
AppCopyright=Copyright (c) 2026 SentinelFace
WizardStyle=Modern
DefaultDirName={localappdata}\SentinelFace
DefaultGroupName=SentinelFace
; Per-user install requires no admin rights.  Use "/ALLUSERS" to install
; system-wide instead.
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=SentinelFace_Setup
Compression=lzma2
SolidCompression=yes
SetupIconFile=..\gui\icon.ico

[Files]
Source: "..\dist\SentinelFace.exe"; DestDir: "{app}"
Source: "..\dist\SentinelFaceService\*"; DestDir: "{app}\SentinelFaceService"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\models\*.onnx"; DestDir: "{app}\models"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; DestName: "SentinelFace_README.txt"
; Haarcascades for the fallback detector (used when the frozen models are
; missing); also present inside the exe as a PyInstaller data set.
; (see _find() in guard.py)

[Tasks]
Name: "startup"; Description: "Start the SentinelFace monitor automatically at login (hidden, privacy-LED duty cycle)"; Flags: unchecked

[Icons]
Name: "{group}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"
Name: "{commonstartup}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; Parameters: "--monitor"; WorkingDir: "{app}"; Tasks: startup

[Registry]
Root: HKLM32; Subkey: "software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"
; Per-user copy as well (modern installs are per-user)
Root: HKCU; Subkey: "software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"

[Run]
Filename: "{app}\SentinelFace.exe"; Description: "Launch SentinelFace now"; Flags: postinstall skipifsilent unchecked


[Code]

procedure CurUninstallStepChanged(CurStep: TUninstallStep);
begin
  if CurStep = usUninstall then
  begin
    DeleteFile(ExpandConstant('{userappdata}\Microsoft\Windows\Start Menu\Programs\Startup\SentinelFace.lnk'));
  end;
end;
