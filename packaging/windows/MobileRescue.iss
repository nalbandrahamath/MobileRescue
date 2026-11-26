; Inno Setup script -> dist\MobileRescue-<version>-windows-setup.exe
; Built by build_windows.ps1, which passes AppVersion and SourceDir.
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\MobileRescue"
#endif

[Setup]
AppId={{6F0F7A8E-3C1B-4B7E-9C77-0B5D2B7A9E11}
AppName=MobileRescue
AppVersion={#AppVersion}
AppPublisher=MobileRescue
DefaultDirName={autopf}\MobileRescue
DefaultGroupName=MobileRescue
OutputBaseFilename=MobileRescue-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\MobileRescue.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\MobileRescue"; Filename: "{app}\MobileRescue.exe"
Name: "{group}\Uninstall MobileRescue"; Filename: "{uninstallexe}"
Name: "{autodesktop}\MobileRescue"; Filename: "{app}\MobileRescue.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MobileRescue.exe"; Description: "Launch MobileRescue"; Flags: nowait postinstall skipifsilent

[Messages]
FinishedLabel=MobileRescue is installed.%n%niPhone/iPad support needs Apple's USB driver: install "Apple Devices" (Microsoft Store) or iTunes if you have not already.%nAndroid phones may need the manufacturer's USB driver.
