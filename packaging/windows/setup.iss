[Setup]
AppId={{A840EFCA-5B2C-4807-B8F9-B4B49F20F820}
AppName=Destroy Duplicate Files
AppVersion={#AppVersion}
AppPublisher=Destroy Duplicate Files contributors
AppPublisherURL=https://github.com/GogoFC/destroy-duplicate-files
DefaultDirName={localappdata}\Programs\Destroy Duplicate Files
DefaultGroupName=Destroy Duplicate Files
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\DestroyDuplicateFiles.exe
SetupIconFile=..\..\build\destroy-duplicate-files.ico
OutputDir=..\..\dist
OutputBaseFilename=DestroyDuplicateFilesSetup-x64
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\..\dist\DestroyDuplicateFiles\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\build\windows-notices\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Destroy Duplicate Files"; Filename: "{app}\DestroyDuplicateFiles.exe"; WorkingDir: "{app}"; IconFilename: "{app}\DestroyDuplicateFiles.exe"
