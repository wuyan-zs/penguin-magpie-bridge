$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run .venv\Scripts\python.exe -m pip install -r requirements.txt first.' }

$testProfile = Join-Path $env:TEMP "PenguinGoMagpie-preview-$PID"
if (Test-Path -LiteralPath $testProfile) { throw "Preview profile already exists: $testProfile" }
New-Item -ItemType Directory -Path $testProfile | Out-Null
$candidate = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$candidate.Start()
$previewPort = $candidate.LocalEndpoint.Port
$candidate.Stop()
$oldData = $env:PENGUIN_MAGPIE_DATA_DIR
$oldProgram = $env:PENGUIN_MAGPIE_PROGRAM_DIR
$oldPythonPath = $env:PYTHONPATH
$env:PENGUIN_MAGPIE_DATA_DIR = $testProfile
$env:PENGUIN_MAGPIE_PROGRAM_DIR = $projectRoot
$env:PYTHONPATH = Join-Path $projectRoot 'src'
$process = Start-Process -FilePath $python -ArgumentList @((Join-Path $projectRoot 'src\browser_backend.py'), '--port', [string]$previewPort, '--no-browser') -WorkingDirectory $projectRoot -PassThru -WindowStyle Hidden

try {
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    $ready = $false
    do {
        Start-Sleep -Milliseconds 150
        $tcp = [System.Net.Sockets.TcpClient]::new()
        try {
            $connect = $tcp.BeginConnect('127.0.0.1', $previewPort, $null, $null)
            if ($connect.AsyncWaitHandle.WaitOne(250) -and $tcp.Connected) { $connect.AsyncWaitHandle.Close(); $ready = $true; break }
            $connect.AsyncWaitHandle.Close()
        } catch {} finally { $tcp.Dispose() }
    } while ([DateTime]::UtcNow -lt $deadline)
    if (-not $ready) { throw 'Local web service did not start.' }
    if ($process.HasExited) { throw 'Local web service exited before its preview could be opened.' }
    Start-Process "http://127.0.0.1:$previewPort/"
    Write-Output 'Preview opened with an isolated, empty configuration. Stop the task in its PowerShell window with Ctrl+C.'
    while (-not $process.HasExited) { Start-Sleep -Seconds 1; $process.Refresh() }
} finally {
    if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
    $env:PENGUIN_MAGPIE_DATA_DIR = $oldData
    $env:PENGUIN_MAGPIE_PROGRAM_DIR = $oldProgram
    $env:PYTHONPATH = $oldPythonPath
    $resolvedTemp = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
    $resolvedProfile = [System.IO.Path]::GetFullPath($testProfile)
    if (-not $resolvedProfile.StartsWith($resolvedTemp, [System.StringComparison]::OrdinalIgnoreCase)) { throw "Refusing to clean a preview profile outside TEMP: $resolvedProfile" }
    if (Test-Path -LiteralPath $resolvedProfile) { Remove-Item -LiteralPath $resolvedProfile -Recurse -Force }
}
