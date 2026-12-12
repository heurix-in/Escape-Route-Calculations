; Inno Setup script for the EVAQ Windows installer (free: https://jrsoftware.org/isinfo.php).
; Built by .github/workflows/windows-exe.yml after PyInstaller has made dist\EVAQ\.
;   iscc /DAppVersion=1.0.0 /DSourceDir=..\..\dist\EVAQ /DOutputDir=..\..\dist packaging\windows\evaq.iss
; The installer is per-user (no administrator rights needed) and is NOT code-signed.
; With /DWebView2Bootstrapper=<path to MicrosoftEdgeWebview2Setup.exe> it also carries Microsoft's WebView2
; bootstrapper and runs it only when the PC has no WebView2 Runtime (EVAQ's window needs it; Windows 11 and
; up-to-date Windows 10 already have it). The bootstrapper downloads the runtime from Microsoft, so it needs
; internet; without the runtime EVAQ still works, in the web browser.

#ifndef AppVersion
  #define AppVersion "1.0.1"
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
#ifdef WebView2Bootstrapper
Source: "{#WebView2Bootstrapper}"; DestDir: "{tmp}"; DestName: "MicrosoftEdgeWebview2Setup.exe"; Flags: deleteafterinstall; Check: NeedsWebView2
#endif

[Icons]
Name: "{group}\EVAQ"; Filename: "{app}\EVAQ.exe"; WorkingDir: "{app}"; Comment: "Escape route and evacuation time analysis"
Name: "{group}\EVAQ third-party notices"; Filename: "{app}\_internal\THIRD-PARTY-LICENSES.txt"
Name: "{group}\Uninstall EVAQ"; Filename: "{uninstallexe}"
Name: "{autodesktop}\EVAQ"; Filename: "{app}\EVAQ.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
#ifdef WebView2Bootstrapper
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft Edge WebView2 Runtime (needed for the EVAQ window)..."; Flags: waituntilterminated; Check: NeedsWebView2
#endif
Filename: "{app}\EVAQ.exe"; Description: "{cm:LaunchProgram,EVAQ}"; Flags: nowait postinstall skipifsilent

; Projects live in %LOCALAPPDATA%\EVAQ and are kept when EVAQ is uninstalled.

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function GoodVersion(V: String): Boolean;
begin
  Result := (V <> '') and (V <> '0.0.0.0');
end;

function WebView2Installed: Boolean;
var
  V: String;
begin
  Result := False;
  if RegQueryStringValue(HKLM32, 'SOFTWARE\' + WebView2Key, 'pv', V) and GoodVersion(V) then Result := True
  else if IsWin64 and RegQueryStringValue(HKLM64, 'SOFTWARE\' + WebView2Key, 'pv', V) and GoodVersion(V) then Result := True
  else if RegQueryStringValue(HKCU, 'Software\' + WebView2Key, 'pv', V) and GoodVersion(V) then Result := True;
end;

function NeedsWebView2: Boolean;
begin
  Result := not WebView2Installed;
end;
