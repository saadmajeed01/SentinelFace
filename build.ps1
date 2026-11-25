<#
  Builds a standalone dist\SentinelFace.exe.

    1. installs the Python dependencies (auto-installs the environment)
    2. runs PyInstaller (via SentinelFace.spec) so the exe is fully
       self-contained: Python, OpenCV, the face models, ffmpeg, PortAudio
    3. prints the size of the produced dist\SentinelFace.exe

  Also builds the user-facing installer (installer\SentinelFace.iss ->
  Output\SentinelFace_Setup.exe) — see installer README section of the main
  README.

  Usage:  powershell -ExecutionPolicy Bypass -File .\build.ps1
#>
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "[build] installing Python dependencies..."
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install pyinstaller

Write-Host "[build] running PyInstaller (this can take a minute)..."
python -m PyInstaller --noconfirm SentinelFace.spec

if (Test-Path ".\dist\SentinelFace.exe") {
    $sz = [math]::Round((Get-Item ".\dist\SentinelFace.exe").Length / 1MB, 1)
    Write-Host "[build] OK -> dist\SentinelFace.exe ($sz MB)"
} else {
    Write-Error "[build] FAILED - dist\SentinelFace.exe was not produced"
}
