param(
    [Parameter(Mandatory)]
    [string]$Compiler
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

New-Item -ItemType Directory -Force build, dist | Out-Null
$artwork = (Resolve-Path 'assets/icons/512x512/destroy-duplicate-files.png').Path
$executableIcon = Join-Path (Resolve-Path 'build').Path 'destroy-duplicate-files.ico'
python -c "import sys; from PIL import Image; Image.open(sys.argv[1]).convert('RGBA').save(sys.argv[2], bitmap_format='bmp')" $artwork $executableIcon
python packaging/windows/notices.py
$notices = (Resolve-Path 'build/windows-notices').Path

$options = @(
    '--noconfirm', '--windowed', '--specpath', 'build', '--icon', $executableIcon,
    '--add-data', "$($artwork):destroy_duplicate_files"
)
python -m PyInstaller @options --onedir --name DestroyDuplicateFiles packaging/windows/launch.py
python -m PyInstaller @options --onefile --name DestroyDuplicateFiles-Standalone-x64 --add-data "$($notices):licenses" packaging/windows/launch.py

$version = python -c "from importlib.metadata import version; print(version('destroy-duplicate-files'))"
& $Compiler "/DAppVersion=$version" packaging/windows/setup.iss
