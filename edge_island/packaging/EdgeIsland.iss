#ifndef MyVersion
  #error Build setup with build_setup.py
#endif

[Setup]
AppId=EdgeIsland
AppName=Edge Island
AppVersion={#MyVersion}
AppPublisher=Guruvishnu444
AppPublisherURL=https://guruvishnu444.github.io/Dynamic-island/
AppUpdatesURL=https://github.com/Guruvishnu444/Dynamic-island/releases
DefaultDirName={localappdata}\Programs\Edge Island
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist\installer
OutputBaseFilename=EdgeIslandSetup
SetupIconFile=EdgeIsland.ico
UninstallDisplayIcon={app}\EdgeIsland.exe
VersionInfoVersion={#MyVersion}.0
VersionInfoDescription=Edge Island for Windows
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no
RestartApplications=no
UsePreviousTasks=yes

[Tasks]
Name: "startup"; Description: "Start Edge Island when I sign in to Windows"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\build\windows\dist\EdgeIsland\*"; DestDir: "{app}"; Excludes: "__pycache__,*.pyc,*.log,*.tmp"; Flags: ignoreversion recursesubdirs createallsubdirs

[INI]
Filename: "{app}\installed.ini"; Section: "EdgeIsland"; Key: "Version"; String: "{#MyVersion}"; Flags: uninsdeleteentry uninsdeletesectionifempty

[Icons]
Name: "{userprograms}\Edge Island"; Filename: "{app}\EdgeIsland.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\Edge Island"; Filename: "{app}\EdgeIsland.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Check: not IsUpdate

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "EdgeIsland"; ValueData: """{app}\EdgeIsland.exe"""; Tasks: startup; Check: not IsUpdate
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "EdgeIsland"; Flags: deletevalue; Check: DisableStartup

[Run]
Filename: "{app}\EdgeIsland.exe"; WorkingDir: "{app}"; Description: "Launch Edge Island"; Flags: nowait postinstall skipifsilent
Filename: "{app}\EdgeIsland.exe"; WorkingDir: "{app}"; Flags: nowait; Check: IsUpdate

[UninstallDelete]
Type: files; Name: "{app}\installed.ini"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  IslandMutex = 'Local\EdgeIsland_SingleInstance_Mutex';

var
  StartupLoaded: Boolean;

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:EDGEUPDATE|0}') = '1';
end;

function DisableStartup: Boolean;
begin
  Result := not IsUpdate and not WizardIsTaskSelected('startup');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID <> wpSelectTasks) or StartupLoaded or WizardSilent then Exit;
  StartupLoaded := True;
  if FileExists(AddBackslash(WizardDirValue) + 'installed.ini') then
  begin
    if RegValueExists(HKCU, RunKey, 'EdgeIsland') then
      WizardSelectTasks('startup')
    else
      WizardSelectTasks('!startup');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  I: Integer;
begin
  Result := '';
  if IsUpdate then
  begin
    for I := 1 to 100 do
    begin
      if not CheckForMutexes(IslandMutex) then Break;
      Sleep(100);
    end;
    Sleep(800);
  end;
  if CheckForMutexes(IslandMutex) then
    Result := 'Quit Edge Island from the Windows system tray, then try again.';
end;

function InitializeUninstall: Boolean;
begin
  Result := not CheckForMutexes(IslandMutex);
  if not Result then
    SuppressibleMsgBox('Quit Edge Island from the Windows system tray before uninstalling.', mbInformation, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cmd: String;
begin
  if CurUninstallStep = usUninstall then
    if RegQueryStringValue(HKCU, RunKey, 'EdgeIsland', Cmd) then
      if CompareText(Cmd, ExpandConstant('"{app}\EdgeIsland.exe"')) = 0 then
        RegDeleteValue(HKCU, RunKey, 'EdgeIsland');
end;
