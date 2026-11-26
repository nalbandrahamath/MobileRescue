# Build MobileRescue for Windows: PyInstaller app + bundled device tools + Inno Setup installer.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build_windows.ps1 -IosToolsDir C:\path\to\ios-tools
#
# -IosToolsDir: folder with libimobiledevice .exe files and their DLLs
#               (collect_msys2_tools.sh produces one from MSYS2). Optional: without it, iOS features are disabled.
# Needs: Python 3.10+ with tkinter, Inno Setup 6 (iscc.exe) for the installer step.
param(
    [string]$IosToolsDir = "",
    [string]$Python = "python"
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root
$Version = & $Python -c "import mobilerescue; print(mobilerescue.__version__)"

Write-Host "==> Python build environment"
if (-not (Test-Path ".build-venv\Scripts\pyinstaller.exe")) {
    & $Python -m venv .build-venv
    & .build-venv\Scripts\pip.exe install -q pyinstaller
}

Write-Host "==> PyInstaller"
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
& .build-venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name MobileRescue run_mobilerescue.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$Tools = "dist\MobileRescue\tools"
New-Item -ItemType Directory -Force $Tools | Out-Null

Write-Host "==> Android platform-tools (Google)"
$tmp = Join-Path $env:TEMP "mr-pt"
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
New-Item -ItemType Directory $tmp | Out-Null
Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile "$tmp\pt.zip"
Expand-Archive "$tmp\pt.zip" -DestinationPath $tmp
Copy-Item "$tmp\platform-tools\adb.exe", "$tmp\platform-tools\fastboot.exe", "$tmp\platform-tools\AdbWinApi.dll", "$tmp\platform-tools\AdbWinUsbApi.dll" $Tools

if ($IosToolsDir -and (Test-Path $IosToolsDir)) {
    Write-Host "==> iOS tools from $IosToolsDir"
    Copy-Item "$IosToolsDir\*" $Tools -Recurse -Force
} else {
    Write-Warning "No -IosToolsDir given: the installer will contain Android tools only."
}

Write-Host "==> Smoke test"
& "$Tools\adb.exe" version | Select-Object -First 1
if (Test-Path "$Tools\ideviceinfo.exe") { & "$Tools\ideviceinfo.exe" --version }
if (-not (Test-Path "dist\MobileRescue\MobileRescue.exe")) { throw "MobileRescue.exe missing" }

Write-Host "==> Installer"
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found - install it from jrsoftware.org (or: choco install innosetup)" }
& $iscc "/DAppVersion=$Version" "/DSourceDir=$Root\dist\MobileRescue" "/O$Root\dist" packaging\windows\MobileRescue.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Get-ChildItem dist\*.exe | Format-Table Name, Length
