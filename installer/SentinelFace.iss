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
Name: "service"; Description: "Register the SentinelFace Windows service (Manual start; Administrators only can stop it)"; Flags: unchecked

[Icons]
Name: "{group}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Comment: "Face-aware security monitor"
Name: "{autodesktop}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Tasks: desktopicon
Name: "{userstartup}\SentinelFace"; Filename: "{app}\SentinelFace.exe"; Parameters: "--monitor"; WorkingDir: "{app}"; IconFilename: "{app}\SentinelFace.exe"; Tasks: startup

[Registry]
Root: HKLM; Subkey: "Software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\SentinelFace"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey

[Run]
Filename: "{app}\SentinelFace.exe"; Description: "Launch SentinelFace now"; Flags: postinstall skipifsilent unchecked
; Optional service registration (Startup type can be changed in services.msc)
Filename: "{sys}\sc.exe"; Parameters: "create SentinelFaceMonitor start= demand binPath= ""{app}\SentinelFaceService\SentinelFaceService.exe"""; Tasks: service; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "description SentinelFaceMonitor ""SentinelFace face-aware duty-cycled monitor"""; Tasks: service; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "sdset SentinelFaceMonitor D:(A;;CCDCLCSWRPDTLOCRSDRCWDWO;;;SY)(A;;CCDCLCSWRPDTLOCRSDRCWDWO;;;BA)"; Tasks: service; Flags: runhidden

[Code]
{ Blocking prerequisite checks. Safe download of the VC++ runtime is
  performed by build.ps1 (SHA-256 verified); at install time a missing
  runtime is reported with the official link. }
function InitializeSetup(): Boolean;
var
  V: TWindowsVersion;
  CamValue: string;
begin
  Result := True;
  GetWindowsVersionEx(V);
  if V.Major < 10 then
  begin
    MsgBox('SentinelFace requires Windows 10 or 11 (x64). See https://www.microsoft.com/windows/windows-11', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  if not IsAdmin then
  begin
    MsgBox('Administrator rights are required to install SentinelFace to Program Files. See https://support.microsoft.com/windows/administrator-account', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  if not FileExists(ExpandConstant('{sys}\vcruntime140.dll')) then
  begin
    MsgBox('Missing prerequisite: Visual C++ 2015-2022 redistributable. Download the official x64 package from https://aka.ms/vs/17/release/vc_redist.x64.exe and install it, then run this installer again.', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  if RegQueryStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged', 'Value', CamValue) then
    if LowerCase(CamValue) = 'deny' then
    begin
      MsgBox('Camera access is OFF for desktop apps. Open Settings > Privacy & security > Camera (ms-settings:privacy-webcam) and turn ON "Let desktop apps access your camera", then run this installer again.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
end;

procedure CurUninstallStepChanged(CurStep: TUninstallStep);
var
  DummyResultCode: Integer;
begin
  if CurStep = usUninstall then
  begin
    DeleteFile(ExpandConstant('{userstartup}\SentinelFace.lnk'));
    { Remove the service if it was registered by the optional task. }
    if FileExists(ExpandConstant('{app}\SentinelFaceService\SentinelFaceService.exe')) then
      Exec(ExpandConstant('{sys}\sc.exe'), 'delete SentinelFaceMonitor', '', SW_HIDE, ewWaitUntilTerminated, DummyResultCode);
  end;
end;
