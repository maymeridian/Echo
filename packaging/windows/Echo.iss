; packaging/windows/Echo.iss
; Author: maymeridian
; Description: The installer of Echo's Windows app, compiled by build.py with Inno Setup 6.
;              - Installs for the current user only, so it needs no administrator.
;              - An update replaces the program and leaves voices and takes alone: they are in
;                %LOCALAPPDATA%\Echo, not in the program's folder.
;              - Removing Echo asks whether to delete them too, and keeps them unless told to.
;              - build.py gives Version, Folder (the app's files), Longest (the length of the
;                longest path in it) and Icon on the command line.

#define AppId "maymeridian.Echo"

[Setup]
; Identifies Echo to Windows; a later version with the same id updates this one.
AppId={{0D2A6C5E-6B0F-4E0B-9C57-3E7D5B0C7A41}
AppName=Echo
AppVersion={#Version}
AppVerName=Echo {#Version}
AppPublisher=maymeridian
AppPublisherURL=https://maymeridian.dev/projects/echo/
VersionInfoVersion={#Version}.0
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
DefaultDirName={localappdata}\Programs\Echo
DisableProgramGroupPage=yes
DisableReadyPage=yes
; Echo.exe holds this mutex while it runs, so Echo is closed before its files are replaced.
AppMutex={#AppId}
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\Echo.exe
UninstallDisplayName=Echo
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4

[Messages]
; The title of the question about the voices when Echo is removed; Inno's own is "Uninstall".
UninstallAppTitle=Echo Uninstall

[Tasks]
Name: "desktopicon"; Description: "Put Echo on the desktop"; Flags: unchecked

[InstallDelete]
; Files that a newer version no longer has, and ones added by an update of the downloader.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\models"

[Files]
Source: "{#Folder}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Echo"; Filename: "{app}\Echo.exe"; AppUserModelID: "{#AppId}"
Name: "{autodesktop}\Echo"; Filename: "{app}\Echo.exe"; AppUserModelID: "{#AppId}"; Tasks: desktopicon

[Run]
; Opened by Explorer, as from the Start menu. Opened by Setup, Echo would take over the settings
; of the program Setup was opened from, and Firefox's make Windows load the DLLs in System32
; before those that come with a program.
Filename: "{win}\explorer.exe"; Parameters: """{app}\Echo.exe"""; Description: "Open Echo"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
; The page's cache and the logs. Voices and takes are in the data folder beside them.
Type: filesandordirs; Name: "{localappdata}\Echo\webview"
Type: files; Name: "{localappdata}\Echo\echo.log"
Type: files; Name: "{localappdata}\Echo\echo.previous.log"
Type: files; Name: "{localappdata}\Echo\window.txt"

[Code]
{ Windows allows 259 characters in a path: a folder too deep for Echo's files is refused
  before anything is copied. }
function NextButtonClick(Page: Integer): Boolean;
begin
  Result := (Page <> wpSelectDir) or (Length(WizardDirValue) + 1 + {#Longest} <= 259);
  if not Result then
    SuppressibleMsgBox('That folder is too deep: with Echo''s files in it, some paths would be ' +
        'longer than Windows allows. Choose one nearer the start of the drive.',
        mbError, MB_OK, IDOK);
end;

{ After the program is removed, asks about the voices and takes. A silent removal keeps them. }
procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  if Step <> usPostUninstall then
    exit;
  Data := ExpandConstant('{localappdata}\Echo\data');
  if DirExists(Data) and not UninstallSilent then
    if MsgBox('Delete your voices, lines and takes too?' + #13#10#13#10 +
        'They are in ' + Data + '. If you keep them, a later installation of Echo finds them.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(Data, True, True, True);
  RemoveDir(ExpandConstant('{localappdata}\Echo'));
end;
