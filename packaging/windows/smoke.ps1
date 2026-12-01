$ErrorActionPreference = 'Stop'

function Assert-AppWindow([string]$Executable) {
    $app = Start-Process -FilePath $Executable -PassThru
    try {
        $deadline = (Get-Date).AddSeconds(30)
        do {
            $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($app.Id)"
            $ids = @($app.Id; $children | ForEach-Object ProcessId)
            $window = Get-Process -Id $ids -ErrorAction SilentlyContinue |
                Where-Object MainWindowTitle -eq 'Destroy Duplicate Files'
            if ($window) { return }
            if ($app.HasExited) { throw "$Executable exited with code $($app.ExitCode)." }
            Start-Sleep -Milliseconds 250
        } while ((Get-Date) -lt $deadline)
        throw "The app window did not appear for $Executable."
    } finally {
        if (-not $app.HasExited) {
            taskkill.exe /PID $app.Id /T /F | Out-Null
        }
    }
}

Assert-AppWindow 'dist/DestroyDuplicateFiles-Standalone-x64.exe'

$silent = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-'
$setup = Start-Process -FilePath 'dist/DestroyDuplicateFilesSetup-x64.exe' -ArgumentList $silent -Wait -PassThru
if ($setup.ExitCode -ne 0) { throw "Setup failed with code $($setup.ExitCode)." }

$appDir = Join-Path $env:LOCALAPPDATA 'Programs\Destroy Duplicate Files'
$installedApp = Join-Path $appDir 'DestroyDuplicateFiles.exe'
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Programs')) 'Destroy Duplicate Files.lnk'
if (-not (Test-Path $shortcutPath -PathType Leaf)) { throw 'Start menu shortcut is missing.' }
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
if ($shortcut.TargetPath -ne $installedApp) { throw "Unexpected shortcut target: $($shortcut.TargetPath)" }
if (-not $shortcut.IconLocation.StartsWith("$installedApp,", [StringComparison]::OrdinalIgnoreCase)) {
    throw "Unexpected shortcut icon: $($shortcut.IconLocation)"
}
if ((Get-FileHash $installedApp).Hash -ne (Get-FileHash 'dist/DestroyDuplicateFiles/DestroyDuplicateFiles.exe').Hash) {
    throw 'The installed executable differs from the icon-bearing bundle.'
}
Assert-AppWindow $installedApp

$uninstall = Start-Process -FilePath (Join-Path $appDir 'unins000.exe') -ArgumentList $silent -Wait -PassThru
if ($uninstall.ExitCode -ne 0) { throw "Uninstall failed with code $($uninstall.ExitCode)." }
if (Test-Path $shortcutPath) { throw 'Uninstall left the Start menu shortcut behind.' }
