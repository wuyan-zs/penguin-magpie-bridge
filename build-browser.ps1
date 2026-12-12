$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$outputDirectory = Join-Path $projectRoot 'release-browser'
$workDirectory = Join-Path $projectRoot 'build\lightweight'
$rendererDirectory = Join-Path $projectRoot 'src\renderer'
$iconPath = Join-Path $projectRoot 'src\assets\penguin-magpie.ico'
$entryPoint = Join-Path $projectRoot 'src\browser_backend.py'
$exe = Join-Path $outputDirectory 'PenguinGo-Magpie-2.1.2-portable.exe'

if (-not (Test-Path -LiteralPath $python)) {
    throw 'Python build environment is missing. Run: py -3.11 -m venv .venv; .venv\Scripts\python -m pip install -r requirements.txt'
}

Push-Location $projectRoot
try {
    & $python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name 'PenguinGo-Magpie-2.1.2-portable' `
        --distpath $outputDirectory `
        --workpath $workDirectory `
        --specpath $workDirectory `
        --icon $iconPath `
        --add-data "$rendererDirectory;renderer" `
        --add-data "$iconPath;." `
        --optimize 2 `
        --exclude-module PySide6 `
        --exclude-module httpx `
        --exclude-module httpcore `
        --exclude-module pystray `
        --exclude-module PIL `
        --exclude-module mmsp `
        --exclude-module anthropic `
        --exclude-module openai `
        --exclude-module flask `
        --exclude-module google `
        --exclude-module google.api_core `
        --exclude-module google.auth `
        --exclude-module google.cloud `
        --exclude-module google.genai `
        --exclude-module boto3 `
        --exclude-module botocore `
        $entryPoint
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE." }
    if (-not (Test-Path -LiteralPath $exe)) { throw "PyInstaller did not create the expected executable: $exe" }

    $probeDirectory = Join-Path $env:TEMP "PenguinGoMagpie-light-build-probe-$PID"
    if (Test-Path -LiteralPath $probeDirectory) { throw "Build probe directory already exists: $probeDirectory" }
    New-Item -ItemType Directory -Path $probeDirectory | Out-Null
    try {
        $env:PENGUIN_MAGPIE_DATA_DIR = $probeDirectory
        $env:PENGUIN_MAGPIE_PROGRAM_DIR = $probeDirectory
        & $exe --check --no-browser
        if ($LASTEXITCODE -ne 0) { throw "Packaged configuration check failed with exit code $LASTEXITCODE." }
        $preservedSettings = Join-Path $projectRoot 'release-browser\PenguinGoMagpie.data\PenguinGoMagpie.settings.json'
        if (Test-Path -LiteralPath $preservedSettings) {
            & $python -c 'import sys; from pathlib import Path; sys.path.insert(0, str(Path.cwd()/"src")); from settings_store import load_settings; p=Path(sys.argv[1]); s=load_settings(p); print("Existing DPAPI configuration validated. Accounts:", len(s["accounts"]))' $preservedSettings
            if ($LASTEXITCODE -ne 0) { throw 'The existing release-browser settings no longer decrypt.' }
        }
    } finally {
        Remove-Item Env:PENGUIN_MAGPIE_DATA_DIR -ErrorAction SilentlyContinue
        Remove-Item Env:PENGUIN_MAGPIE_PROGRAM_DIR -ErrorAction SilentlyContinue
        $resolvedTemp = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
        $resolvedProbe = [System.IO.Path]::GetFullPath($probeDirectory)
        if (-not $resolvedProbe.StartsWith($resolvedTemp, [System.StringComparison]::OrdinalIgnoreCase)) { throw "Refusing to clean a build probe outside TEMP: $resolvedProbe" }
        Remove-Item -LiteralPath $resolvedProbe -Recurse -Force
    }

    $resolvedExe = (Resolve-Path -LiteralPath $exe).Path
    if (-not $resolvedExe.StartsWith([System.IO.Path]::GetFullPath($outputDirectory), [System.StringComparison]::OrdinalIgnoreCase)) { throw "Unexpected packaged EXE location: $resolvedExe" }
    $sizeBytes = (Get-Item -LiteralPath $resolvedExe).Length
    Write-Output "Built: $resolvedExe ($([math]::Round($sizeBytes / 1MB, 1)) MB; $sizeBytes bytes)"
} finally {
    Pop-Location
}
