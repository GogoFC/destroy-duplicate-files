param(
    [Parameter(Mandatory)]
    [string]$Compiler
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$artwork = 'assets/icons/512x512/destroy-duplicate-files.png'
$executableIcon = 'build/destroy-duplicate-files.ico'
New-Item -ItemType Directory -Force build, dist | Out-Null
python -c "from PIL import Image; Image.open('$artwork').convert('RGBA').save('$executableIcon', bitmap_format='bmp')"
python packaging/windows/notices.py

$options = @(
    '--noconfirm', '--windowed', '--specpath', 'build', '--icon', $executableIcon,
    '--add-data', "$($artwork):destroy_duplicate_files"
)
python -m PyInstaller @options --onedir --name DestroyDuplicateFiles packaging/windows/launch.py
python -m PyInstaller @options --onefile --name DestroyDuplicateFiles-Standalone-x64 --add-data 'build/windows-notices:licenses' packaging/windows/launch.py

$version = python -c "from importlib.metadata import version; print(version('destroy-duplicate-files'))"
& $Compiler "/DAppVersion=$version" packaging/windows/setup.iss
