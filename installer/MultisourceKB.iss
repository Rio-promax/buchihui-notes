; =====================================================================
; MultisourceKB Inno Setup Script (v0.3.0)
; =====================================================================

#define AppName "不吃灰收藏"
#define AppVersion "0.3.0"
#define AppPublisher "MultisourceKB Project"
#define AppExeName "MultisourceKB.exe"
#ifndef StagingDir
  #define StagingDir "..\local\dist\MultisourceKB-win-x64"
#endif

[Setup]
AppId={{8F6B7A9E-4C12-4F8B-9B31-5E2A11260300}}
AppName={#AppName}
AppVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName}安装程序
VersionInfoVersion={#AppVersion}
SetupIconFile=..\src\services\desktop-shell\ProductIcon.ico
UninstallDisplayIcon={app}\{#AppExeName}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\MultisourceKB
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
AppMutex=Local\MultisourceKB_SingleInstance_Mutex
CloseApplications=force
OutputDir=..\local\dist
OutputBaseFilename={#AppName}-Setup-v{#AppVersion}-win-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Main build output files from dist staging directory (recursive)
Source: "{#StagingDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
Name: "{autoprograms}\{#AppName}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autoprograms}\{#AppName}\导出诊断信息"; Filename: "{app}\tools\导出诊断信息.cmd"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
// By default, Inno Setup removes files installed under {app}.
// User data under %LOCALAPPDATA%\MultisourceKB remains outside {app}.
// The uninstall prompt below optionally removes that user data.

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    UserDataDir := ExpandConstant('{localappdata}\MultisourceKB');
    if DirExists(UserDataDir) then
    begin
      if SuppressibleMsgBox('是否同时清理用户本地知识库与配置数据目录？' + #13#10 + UserDataDir, mbConfirmation, MB_YESNO, IDNO) = IDYES then
      begin
        DelTree(UserDataDir, True, True, True);
      end;
    end;
  end;
end;
