$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$tools = Join-Path $root 'tools'
$stage = Join-Path $tools ('.install-' + [guid]::NewGuid().ToString('N'))
$success = $false
try {
    $running = $false
    try {
        $health = Invoke-RestMethod 'http://127.0.0.1:8765/api/health' -TimeoutSec 2
        $running = ($health.type -eq 'glassbridge_host')
    } catch {}
    if ($running) { throw 'GlassBridge is still running. Quit GlassBridge from its tray icon first.' }
    if (Get-Process -Name scrcpy -ErrorAction SilentlyContinue) { throw 'Close your scrcpy mirror window first.' }

    Write-Host 'Sources: Google Android SDK Platform-Tools and official Genymobile scrcpy release.'
    Write-Host 'Google SDK terms: https://developer.android.com/tools/releases/platform-tools'
    Write-Host 'scrcpy release: https://github.com/Genymobile/scrcpy/releases/tag/v5.1'
    $answer = Read-Host 'Agree to download/install these tools and restart the local ADB service? (Y/N)'
    if ($answer -notmatch '^[Yy]$') { throw 'Installation cancelled.' }

    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
    if ($arch -eq 'ARM64') {
        $variant = 'winarm64'
        $hash = 'd8ef91552640f896fd79a8d09e0ed7b8dac7fc43263e26e4203b680c7a287ddc'
    } elseif ($arch -eq 'AMD64') {
        $variant = 'win64'
        $hash = 'c605b06a5875f54dcceecc499dcee0eca0e3102ecfacf738660c12dbcbdc78d4'
    } else {
        $variant = 'win32'
        $hash = 'cc2a110e7caa93f32aa2c9a0cc2d5e8158fabfb07e30e38a276f04839986b641'
    }
    $asset = "scrcpy-$variant-v5.1"
    $adbZip = Join-Path $stage 'platform-tools.zip'
    $scrcpyZip = Join-Path $stage 'scrcpy.zip'
    Write-Host '[1/4] Downloading official Google ADB...'
    Invoke-WebRequest -UseBasicParsing 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $adbZip
    Write-Host '[2/4] Downloading official scrcpy v5.1...'
    Invoke-WebRequest -UseBasicParsing "https://github.com/Genymobile/scrcpy/releases/download/v5.1/$asset.zip" -OutFile $scrcpyZip
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $scrcpyZip).Hash.ToLowerInvariant() -ne $hash) {
        throw 'scrcpy hash did not match the official release. Nothing was installed.'
    }
    Write-Host '[3/4] Extracting and checking tools...'
    Expand-Archive -LiteralPath $adbZip -DestinationPath $stage -Force
    Expand-Archive -LiteralPath $scrcpyZip -DestinationPath $stage -Force
    $adbNew = Join-Path $stage 'platform-tools'
    $scrcpyNew = Join-Path $stage $asset
    $adbExe = Join-Path $adbNew 'adb.exe'
    $scrcpyExe = Join-Path $scrcpyNew 'scrcpy.exe'
    if (!(Test-Path -LiteralPath $adbExe) -or !(Test-Path -LiteralPath $scrcpyExe)) {
        throw 'Unexpected archive layout. Nothing was installed.'
    }
    $adbVersion = & $adbExe version
    if ($LASTEXITCODE -ne 0) { throw 'ADB version check failed.' }
    $adbVersion | Write-Host
    $scrcpyVersion = & $scrcpyExe --version
    if ($LASTEXITCODE -ne 0) { throw 'scrcpy version check failed.' }
    $scrcpyVersion | Write-Host

    Write-Host '[4/4] Installing local tools and restarting ADB...'
    $ErrorActionPreference = "Continue"
    & $adbExe kill-server 2>$null
    $ErrorActionPreference = "Stop"
    Start-Sleep -Milliseconds 500
    $backups = @()
    $installed = @()
    try {
        foreach ($item in @(@{Name='platform-tools'; Source=$adbNew}, @{Name='scrcpy'; Source=$scrcpyNew})) {
            $dest = Join-Path $tools $item.Name
            if (Test-Path -LiteralPath $dest) {
                $backup = Join-Path $stage ($item.Name + '-backup')
                Move-Item -LiteralPath $dest -Destination $backup
                $backups += @{Dest=$dest; Backup=$backup}
            }
            Move-Item -LiteralPath $item.Source -Destination $dest
            $installed += $dest
        }
        $newAdb = Join-Path $tools 'platform-tools\adb.exe'
        $ErrorActionPreference = "Continue"
        & $newAdb start-server
        $adbExit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($adbExit -ne 0) { throw 'New ADB server could not start.' }
        $success = $true
    } catch {
        foreach ($dest in $installed) {
            if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
        }
        foreach ($item in $backups) {
            if (Test-Path -LiteralPath $item.Backup) { Move-Item -LiteralPath $item.Backup -Destination $item.Dest }
        }
        throw
    }
    Write-Host 'Success. GlassBridge will prefer these local tools to any old ADB on PATH.' -ForegroundColor Green
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    Write-Host 'Manual alternative: winget install --exact --id Google.PlatformTools; winget install --exact --id Genymobile.scrcpy'
    exit 1
} finally {
    if ($success -and (Test-Path -LiteralPath $stage)) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    } elseif (Test-Path -LiteralPath $stage) {
        Write-Host "Temporary installation files kept at $stage"
    }
}
