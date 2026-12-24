; Inno Setup script for the Sims 4 Multiplayer companion app.
; Built by tools\build_release.py, which passes /DAppVersion=... /DSourceDir=...

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F1C2B7E-4D3A-4B8E-9C51-53344D500001}
AppName=Sims 4 Multiplayer
AppVersion={#AppVersion}
AppVerName=Sims 4 Multiplayer {#AppVersion}
AppPublisher=S4MP fan project
AppComments=Fan-made multiplayer companion for The Sims 4. Not made by or affiliated with Electronic Arts or Maxis.
VersionInfoVersion={#AppVersion}
VersionInfoDescription=Sims 4 Multiplayer installer
; Per-user install: no administrator rights, no UAC prompt.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Sims 4 Multiplayer
DefaultGroupName=Sims 4 Multiplayer
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=Sims4Multiplayer-Setup-{#AppVersion}
SetupIconFile=s4mp.ico
UninstallDisplayIcon={app}\Sims4Multiplayer.exe
UninstallDisplayName=Sims 4 Multiplayer
InfoBeforeFile=installer_info.txt
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Sims 4 Multiplayer"; Filename: "{app}\Sims4Multiplayer.exe"
Name: "{group}\Uninstall Sims 4 Multiplayer"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Sims 4 Multiplayer"; Filename: "{app}\Sims4Multiplayer.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Sims4Multiplayer.exe"; Description: "Open Sims 4 Multiplayer now"; Flags: nowait postinstall skipifsilent
