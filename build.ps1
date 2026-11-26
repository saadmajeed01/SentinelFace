<#
  Builds two standalone executables:

    dist\SentinelFace.exe          GUI application (via SentinelFace.spec)
    dist\SentinelFaceService\      Windows service folder (onedir, SCM-fast)

    1. installs the Python dependencies (auto-installs the environment)
    2. runs PyInstaller so both exes are fully self-contained: Python,
       OpenCV, face models, ffmpeg, PortAudio, pywin32
    3. prints the size of the produced files

  Also builds the user-facing installer (installer\SentinelFace.iss ->
  installer\Output\SentinelFace_Setup.exe) — see installer README section of
  the main README.

  Usage:  powershell -ExecutionPolicy Bypass -File .\build.ps1

  Set SENTINELFACE_SKIP_PIP=1 when dependencies are already installed from
  the hash-pinned requirements-lock.txt (as in release CI).
  Set SENTINELFACE_SKIP_PREREQS=1 to skip the end-user install-target checks
  on an unprivileged build runner.
#>
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if ($env:SENTINELFACE_SKIP_PREREQS -eq "1") {
    Write-Host "[build] skipping install-target prerequisite check (CI build runner)"
} else {
    Write-Host "[build] checking prerequisites (dry-run, no system changes)..."
    python installer\prereqs.py --dry-run
    if ($LASTEXITCODE -ne 0) {
        Write-Error "[build] prerequisites missing - see the JSON above and official links"
    }
}

if ($env:SENTINELFACE_SKIP_PIP -eq "1") {
    Write-Host "[build] using pre-installed dependencies (SENTINELFACE_SKIP_PIP=1)"
} else {
    Write-Host "[build] installing Python dependencies..."
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    python -m pip install pyinstaller
}

# Fresh clones have no models/ (gitignored). Fetch the OFFICIAL files and
# verify their SHA-256 pins before bundling (integrity-checked, fail closed).
Write-Host "[build] fetching pinned face models into models\ ..."
python installer\fetch_models.py models
if ($LASTEXITCODE -ne 0) {
    Write-Error "[build] model fetch/integrity check failed"
}
# The spec bundles models conditionally; create the folder even if fetch was
# skipped so the service build's --add-data never aborts on a missing path.
New-Item -ItemType Directory -Force -Path ".\models" | Out-Null

# OpenCV's haarcascades live in cv2/data - bundle them for the fallback detector
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"
# PortAudio DLLs live beside the sounddevice *module* (not a package).
$portaudio = python -c "import sounddevice, os; print(os.path.join(os.path.dirname(sounddevice.__file__), '_sounddevice_data', 'portaudio-binaries'))"

Write-Host "[build] running PyInstaller (this can take a minute)..."
python -m PyInstaller --noconfirm SentinelFace.spec

Write-Host "[build] building the Windows service (onedir for fast SCM startup)..."
python -m PyInstaller --noconfirm --clean --onedir --noconsole `
    --name SentinelFaceService `
    --add-data "models;models" `
    --add-data "$cv2data;cv2/data" `
    --collect-all imageio_ffmpeg `
    --collect-submodules sounddevice `
    --add-data "$portaudio;_sounddevice_data/portaudio-binaries" `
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
