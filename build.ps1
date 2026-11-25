<#
 Builds a standalone dist\SentinelFace.exe.

    1. installs the Python dependencies (auto-installs the environment)
    2. runs PyInstaller with the data + hidden-imports needed so the exe
       is fully self-contained (models, OpenCV data, ffmpeg, PortAudio)

Usage:  powershell -ExecutionPolicy Bypass -File .\build.ps1
#>
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "[build] installing Python dependencies..."
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install pyinstaller

# OpenCV's haarcascades live in cv2/data - bundle them for the fallback detector
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"

Write-Host "[build] running PyInstaller (this can take a minute)..."
python -m PyInstaller --noconfirm --clean --onefile --noconsole `
    --name SentinelFace `
    --add-data "models;models" `
    --add-data "$cv2data;cv2/data" `
    --collect-all imageio_ffmpeg `
    --collect-all sounddevice `
    main.py

if (Test-Path ".\dist\SentinelFace.exe") {
    $sz = [math]::Round((Get-Item ".\dist\SentinelFace.exe").Length / 1MB, 1)
    Write-Host "[build] OK -> dist\SentinelFace.exe ($sz MB)"
} else {
    Write-Error "[build] FAILED - dist\SentinelFace.exe was not produced"
}
