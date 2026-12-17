param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = $PSScriptRoot
$BuildRoot = Join-Path $ProjectRoot "build_windows"
$AppDist = Join-Path $BuildRoot "dist\NoMoreType"
$ScannerDist = Join-Path $BuildRoot "scanner_dist"
$PythonCommand = Get-Command $Python -ErrorAction Stop
$PythonExe = $PythonCommand.Source

& $PythonExe -m PyInstaller --version
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is missing in '$PythonExe'. Install dependencies with: $PythonExe -m pip install -r requirements-windows.txt"
}

& $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name NoMoreType `
    --distpath (Join-Path $BuildRoot "dist") `
    --workpath (Join-Path $BuildRoot "work_gui") `
    --specpath (Join-Path $BuildRoot "spec_gui") `
    (Join-Path $ProjectRoot "scan_fonts_gui.py")
if ($LASTEXITCODE -ne 0) {
    throw "Failed to build the NoMoreType GUI."
}

& $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --console `
    --name scan_fonts_v2 `
    --distpath $ScannerDist `
    --workpath (Join-Path $BuildRoot "work_scanner") `
    --specpath (Join-Path $BuildRoot "spec_scanner") `
    (Join-Path $ProjectRoot "scan_fonts_v2.py")
if ($LASTEXITCODE -ne 0) {
    throw "Failed to build the font scanner."
}

$ScannerExe = Join-Path $ScannerDist "scan_fonts_v2.exe"
if (-not (Test-Path -LiteralPath $ScannerExe -PathType Leaf)) {
    throw "Scanner executable was not created: $ScannerExe"
}
Copy-Item -LiteralPath $ScannerExe -Destination $AppDist -Force
Copy-Item `
    -LiteralPath (Join-Path $ProjectRoot "BUILD_WINDOWS.md") `
    -Destination (Join-Path $AppDist "README.md") `
    -Force

$ArchivePath = Join-Path $BuildRoot "NoMoreType-Windows.zip"
Compress-Archive -Path $AppDist -DestinationPath $ArchivePath -Force

Write-Host ""
Write-Host "Windows app created at: $AppDist"
Write-Host "Portable archive created at: $ArchivePath"
Write-Host "Run: $(Join-Path $AppDist 'NoMoreType.exe')"
