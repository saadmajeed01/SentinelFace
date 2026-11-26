; SentinelFace - Windows installer script (Inno Setup 7).
;
; Prerequisites:
;   - dist\SentinelFace.exe              (PyInstaller onefile GUI build)
;   - dist\SentinelFaceService\*         (onedir Windows service)
;   - models\*.onnx                      (YuNet + SFace)
;
; Build:
;   powershell -ExecutionPolicy Bypass -File .\build.ps1   # first
;   & "C:\Program Files\Inno Setup 7\ISCC.exe" installer\SentinelFace.iss
;
; Output: Output\SentinelFace_Setup.exe
;
; Installs to C:\Program Files\SentinelFace (admin required). All user data
; is written by the app to %LOCALAPPDATA%\SentinelFace, never to Program Files.

[Setup]
AppId=SentinelFace
AppName=SentinelFace
AppVersion=2.0.0
AppPublisher=SentinelFace
AppCopyright=Copyright (c) 2026 SentinelFace
WizardStyle=Modern
; Machine-wide install under the real 64-bit Program Files directory
ArchitecturesInstallIn64BitMode=x64
DefaultDirName={commonpf64}\SentinelFace
DefaultGroupName=SentinelFace
PrivilegesRequired=admin
OutputDir=Output
OutputBaseFilename=SentinelFace_Setup
Compression=lzma2
SolidCompression=yes
SetupIconFile=..\gui\icon.ico
UninstallDisplayIcon={app}\SentinelFace.exe
LicenseFile=

[Files]
Source: "..\dist\SentinelFace.exe"; DestDir: "{app}"
Source: "..\dist\SentinelFaceService\*"; DestDir: "{app}\SentinelFaceService"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\models\*.onnx"; DestDir: "{app}\models"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; DestName: "SentinelFace_README.txt"

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut"
Name: "startup"; Description: "Start the SentinelFace monitor automatically at login (hidden, privacy-LED duty cycle)"; Flags: unchecked

[Icons]
Name: "{group}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Comment: "Face-aware security monitor"
Name: "{autodesktop}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Tasks: desktopicon
Name: "{userstartup}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; Parameters: "--monitor"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Tasks: startup

[Registry]
Root: HKLM; Subkey: "Software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey

[Run]
Filename: "{app}\SentinelFace.exe"; Description: "Launch SentinelFace now"; Flags: postinstall skipifsilent unchecked

[Code]
procedure CurUninstallStepChanged(CurStep: TUninstallStep);
begin
  if CurStep = usUninstall then
    DeleteFile(ExpandConstant('{userstartup}\SentinelFace.lnk'));
end;
