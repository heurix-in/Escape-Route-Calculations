; Inno Setup script for the EVAQ Windows installer (free: https://jrsoftware.org/isinfo.php).
; Built by .github/workflows/windows-exe.yml after PyInstaller has made dist\EVAQ\.
;   iscc /DAppVersion=1.0.0 /DSourceDir=..\..\dist\EVAQ /DOutputDir=..\..\dist packaging\windows\evaq.iss
; The installer is per-user (no administrator rights needed) and is NOT code-signed.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\EVAQ"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
; Keep this AppId the same for every release, so new versions upgrade the old one in place.
AppId={{4076CD3C-0902-4B1D-8136-CEBE71326C78}
AppName=EVAQ
AppVersion={#AppVersion}
AppVerName=EVAQ {#AppVersion}
AppPublisher=Heurix
AppPublisherURL=https://www.heurix.in
AppSupportURL=https://www.heurix.in
AppCopyright=Copyright (c) Heurix
VersionInfoVersion={#AppVersion}
VersionInfoCompany=Heurix
VersionInfoDescription=EVAQ - Escape Route & Evacuation Time Analysis setup
DefaultDirName={autopf}\Heurix\EVAQ
DefaultGroupName=Heurix\EVAQ
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=EVAQ-Setup-{#AppVersion}
SetupIconFile=evaq.ico
UninstallDisplayIcon={app}\EVAQ.exe
UninstallDisplayName=EVAQ {#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\EVAQ"; Filename: "{app}\EVAQ.exe"; WorkingDir: "{app}"; Comment: "Escape route and evacuation time analysis"
Name: "{group}\EVAQ third-party notices"; Filename: "{app}\_internal\THIRD-PARTY-LICENSES.txt"
Name: "{group}\Uninstall EVAQ"; Filename: "{uninstallexe}"
Name: "{autodesktop}\EVAQ"; Filename: "{app}\EVAQ.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\EVAQ.exe"; Description: "{cm:LaunchProgram,EVAQ}"; Flags: nowait postinstall skipifsilent

; Projects live in %LOCALAPPDATA%\EVAQ and are kept when EVAQ is uninstalled.
