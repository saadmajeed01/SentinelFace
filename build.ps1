<#
  Builds two standalone executables:

    dist\SentinelFace.exe          GUI application (via SentinelFace.spec)
    dist\SentinelFaceService\      Windows service folder (onedir, SCM-fast)

    1. installs the Python dependencies (auto-installs the environment)
    2. runs PyInstaller so both exes are fully self-contained: Python,
       OpenCV, face models, ffmpeg, PortAudio, pywin32
    3. prints the size of the produced files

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

# Fresh clones have no models/ (gitignored). Download them before bundling.
if (-not (Test-Path ".\models")) {
    Write-Host "[build] downloading face models (~38 MB) into models\ ..."
    python -c "import pathlib, guard; guard.MODELS_DIR = pathlib.Path('models'); guard.MODELS_DIR.mkdir(exist_ok=True); guard.ensure_models()"
}

# OpenCV's haarcascades live in cv2/data - bundle them for the fallback detector
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"

Write-Host "[build] running PyInstaller (this can take a minute)..."
python -m PyInstaller --noconfirm SentinelFace.spec

Write-Host "[build] building the Windows service (onedir for fast SCM startup)..."
python -m PyInstaller --noconfirm --clean --onedir --noconsole `
    --name SentinelFaceService `
    --add-data "models;models" `
    --add-data "$cv2data;cv2/data" `
    --collect-all imageio_ffmpeg `
    --collect-all sounddevice `
    --hidden-import=win32serviceutil `
    --hidden-import=win32service `
    --hidden-import=servicemanager `
    --hidden-import=win32event `
    --hidden-import=win32timezone `
    --hidden-import=win32api `
    --hidden-import=win32con `
    --hidden-import=win32process `
    --hidden-import=win32evtlog `
    --hidden-import=win32evtlogutil `
    --hidden-import=pywintypes `
    --hidden-import=pythoncom `
    --icon=gui/icon.ico `
    service.py

if (Test-Path ".\dist\SentinelFace.exe") {
    $sz = [math]::Round((Get-Item ".\dist\SentinelFace.exe").Length / 1MB, 1)
    Write-Host "[build] OK -> dist\SentinelFace.exe ($sz MB)"
} else {
    Write-Error "[build] FAILED - dist\SentinelFace.exe was not produced"
}
if (Test-Path ".\dist\SentinelFaceService\SentinelFaceService.exe") {
    $sz = [math]::Round((Get-ChildItem ".\dist\SentinelFaceService" -Recurse -File |
        Measure-Object -Property Length -Sum).Sum / 1MB, 1)
    Write-Host "[build] OK -> dist\SentinelFaceService\ ($sz MB)"
} else {
    Write-Warning "[build] SentinelFaceService was not produced"
}
