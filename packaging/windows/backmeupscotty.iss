; Inno Setup 6 installer script for BackMeUpScotty (Windows x64)
; Compiles via ISCC.exe in GitHub Actions with assets\app_icon.ico embedded.

#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif

#define AppName "BackMeUpScotty"
#define AppPublisher "Station 88 Retro (asteng88)"
#define AppURL "https://github.com/asteng88/BackMeUpScotty"
#define AppExeName "BackMeUpScotty.exe"

[Setup]
AppId={{6D2F84C1-3A19-4B72-8F03-4E99D1B00303}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=..\..\release-artifacts
OutputBaseFilename=BackMeUpScotty-{#AppVersion}-windows-x64-setup
SetupIconFile=..\..\assets\app_icon.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\..\dist\BackMeUpScotty\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\{#AppExeName}"; Comment: "8-Bit Retro Turbo Folder Backup Utility"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\{#AppExeName}"; Tasks: desktopicon; Comment: "8-Bit Retro Turbo Folder Backup Utility"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
