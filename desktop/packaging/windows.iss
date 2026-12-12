#define AppName "微风的工具包"
#define AppVersion GetEnv("BREEZE_SETUP_VERSION")
#define AppFiles GetEnv("BREEZE_SETUP_FILES")
#define Driver GetEnv("BREEZE_SETUP_DRIVER")
#define ManifestHash GetSHA256OfFile(GetEnv("BREEZE_SETUP_MANIFEST"))
#define LauncherHash GetSHA256OfFile(GetEnv("BREEZE_SETUP_LAUNCHER"))
#ifdef FixtureAppId
#define ProductId FixtureAppId
#else
#if Driver == ""
#error Production Setup requires the bundled Npcap installer
#endif
#define ProductId "72071201-7851-4EE4-964B-CB19BAEA997F"
#endif
[Setup]
AppId={{{#ProductId}}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\BreezeToolkit
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes
CloseApplications=no
RestartApplications=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\..\resources\images\app\timeline.ico
UninstallFilesDir={code:UninstallDirectory}
; A retired program path can subsequently belong to the user.
UninstallLogMode=overwrite
UninstallDisplayIcon={app}\{#AppName}.exe
OutputDir={#GetEnv("BREEZE_SETUP_OUTPUT")}
OutputBaseFilename=BreezeToolkit-{#AppVersion}-win-x64-setup
Compression=lzma2/normal
WizardStyle=modern

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"

[Files]
Source: "install-program.ps1"; Flags: dontcopy
Source: "flat-4.0.0.sha256.gz"; Flags: dontcopy
Source: "npcap-dependency.ps1"; Flags: dontcopy
#if Driver != ""
Source: "{#Driver}"; DestName: "vendor-npcap.exe"; Flags: dontcopy

#endif
#define GameData "resources\backend\_internal\game_data"
Source: "{#AppFiles}\resources\backend\*"; Excludes: "\_internal\game_data\*"; DestDir: "{tmp}\maintenance"; Flags: dontcopy recursesubdirs
Source: "{#AppFiles}\{#GameData}\*"; DestDir: "{app}\app\{#GameData}"; Flags: ignoreversion uninsneveruninstall recursesubdirs setntfscompression
Source: "{#AppFiles}\*"; Excludes: "\{#GameData}\*"; DestDir: "{app}\app"; Flags: ignoreversion uninsneveruninstall recursesubdirs

Source: "{#GetEnv("BREEZE_SETUP_MANIFEST")}"; DestDir: "{app}\app"; DestName: "installed-files.tsv"; Flags: ignoreversion uninsneveruninstall
Source: "{#GetEnv("BREEZE_SETUP_LAUNCHER")}"; DestDir: "{app}"; DestName: "{#AppName}.exe"; Flags: ignoreversion uninsneveruninstall

[INI]
Filename: "{app}\app\breeze-installed.ini"; Section: "Install"; Key: "ProductId"; String: "{#ProductId}"
Filename: "{app}\app\breeze-installed.ini"; Section: "Install"; Key: "Layout"; String: "1"
Filename: "{app}\app\breeze-installed.ini"; Section: "Install"; Key: "Version"; String: "{#AppVersion}"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Flags: uninsneveruninstall; Check: (not WizardNoIcons) and CanWriteShortcut; AfterInstall: RememberShortcut

[Code]
var
  DriverPage: TWizardPage;
  InstallBox: TNewCheckBox;
  HintText: TNewStaticText;
  DriverEdit: TNewEdit;
  BrowseButton, WebsiteButton: TNewButton;
  PageChecked, HelperReady, DriverDone, RebootRequired: Boolean;
  InitialDriverStatus: Integer;
  NpcapFailure: String;
#if Driver != ""
  BundledDriverReady: Boolean;
#endif

function ExtractNpcapFile(const FileName: String): Boolean;
begin
  Result := False;
  try
    ExtractTemporaryFile(FileName);
    Result := True;
  except
    Log(Format('Npcap Extract %s: %s', [FileName, GetExceptionMessage]));
  end;
end;

function RunHelper(const Action, FileName: String): Integer;
var
  Args: String;
begin
  if not HelperReady then HelperReady := ExtractNpcapFile('npcap-dependency.ps1');
  if not HelperReady then begin
    Result := -1;
    Exit;
  end;
  Args := '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\npcap-dependency.ps1') + '" -Action ' + Action;
  if FileName <> '' then Args := Args + ' -InstallerPath "' + FileName + '"';
  if not Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    Args, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Result) then begin
    Log(Format('Npcap %s: PowerShell could not start (Win32 %d)', [Action, Result]));
    Result := -1;
  end;
  Log(Format('Npcap %s: %d', [Action, Result]));
end;

procedure UpdateControls(Sender: TObject);
begin
  if DriverEdit <> nil then begin
    DriverEdit.Enabled := InstallBox.Checked;
    BrowseButton.Enabled := InstallBox.Checked;
    WebsiteButton.Enabled := InstallBox.Checked;
  end;
end;

procedure BrowseDriver(Sender: TObject);
var
  Candidate: String;
begin
  Candidate := DriverEdit.Text;
  if GetOpenFileName('选择 Npcap 官方安装程序', Candidate, '',
    'Windows 安装程序 (*.exe)|*.exe', 'exe') then DriverEdit.Text := Candidate;
end;

procedure OpenDownload(Sender: TObject);
var
  Code: Integer;
begin
  if not ShellExecAsOriginalUser('open', 'https://npcap.com/#download', '', '', SW_SHOW,
    ewNoWait, Code) then MsgBox('请用浏览器打开 https://npcap.com/#download', mbInformation, MB_OK);
end;

#include "installed-layout.iss"
#ifdef ManifestHash
#include "uninstall-guard.iss"
#endif

procedure InitializeWizard;
begin
  InitializeInstallChoice;
  DriverPage := CreateCustomPage(InstallChoice.ID, '可选组件', '选择是否安装卫戍网卡监听所需的 Windows 驱动。');
  InstallBox := TNewCheckBox.Create(DriverPage);
  InstallBox.Parent := DriverPage.Surface;
  InstallBox.SetBounds(0, 0, DriverPage.SurfaceWidth, ScaleY(24));
  InstallBox.Caption := '安装 Npcap 网卡驱动';
  HintText := TNewStaticText.Create(DriverPage);
  HintText.Parent := DriverPage.Surface;
  HintText.AutoSize := False;
  HintText.WordWrap := True;
  HintText.SetBounds(0, ScaleY(34), DriverPage.SurfaceWidth, ScaleY(52));
#if Driver == ""
  HintText.Caption := '可选择已下载的 Npcap 官方安装文件，也可先到官网获取。跳过即可单独安装工具包。';
  BrowseButton := TNewButton.Create(DriverPage);
  BrowseButton.Parent := DriverPage.Surface;
  BrowseButton.SetBounds(DriverPage.SurfaceWidth - ScaleX(84), ScaleY(90), ScaleX(84), ScaleY(24));
  BrowseButton.Caption := '浏览…';
  BrowseButton.OnClick := @BrowseDriver;
  DriverEdit := TNewEdit.Create(DriverPage);
  DriverEdit.Parent := DriverPage.Surface;
  DriverEdit.SetBounds(0, ScaleY(90), BrowseButton.Left - ScaleX(8), ScaleY(24));
  DriverEdit.ReadOnly := True;
  WebsiteButton := TNewButton.Create(DriverPage);
  WebsiteButton.Parent := DriverPage.Surface;
  WebsiteButton.SetBounds(0, ScaleY(126), ScaleX(148), ScaleY(26));
  WebsiteButton.Caption := '前往 Npcap 官网';
  WebsiteButton.OnClick := @OpenDownload;
#else
  HintText.Caption := '选中后将打开随包提供的 Npcap 安装向导。Windows 可能要求管理员确认。';
#endif
  InstallBox.OnClick := @UpdateControls;
  UpdateControls(nil);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = InstallChoice.ID then ShowInstallDetails;
  if (CurPageID = wpPreparing) and (NpcapFailure <> '') and
    (Pos(NpcapFailure, WizardForm.PreparingLabel.Caption) = 1) then
    WizardForm.PreparingLabel.Caption := NpcapFailure;
  if (CurPageID = DriverPage.ID) and (not PageChecked) then begin
    PageChecked := True;
    InitialDriverStatus := RunHelper('Detect', '');
    if (InitialDriverStatus = 0) or (InitialDriverStatus = 11) then begin
      InstallBox.Caption := '重新安装 Npcap 网卡驱动';
      if InitialDriverStatus = 11 then
        HintText.Caption := 'Npcap 驱动服务已禁用。可勾选重新安装，也可跳过此组件。'
      else HintText.Caption := '已安装 Npcap。可直接继续，也可勾选重新安装。';
    end else if InitialDriverStatus <> 10 then begin
      InstallBox.Caption := '安装或重新安装 Npcap 网卡驱动';
      HintText.Caption := Format('无法检测 Npcap 状态（%d）。可勾选运行安装向导，也可跳过此组件。', [InitialDriverStatus]);
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
#if Driver != ""
var
  Code: Integer;
  Reason: String;
#endif
begin
  Result := True;
  if CurPageID = InstallChoice.ID then begin
    Result := ConfirmInstallChoice;
    if not Result then Exit;
  end;
  if (CurPageID <> DriverPage.ID) or (not InstallBox.Checked) then Exit;
#if Driver != ""
  if not BundledDriverReady then begin
    if not ExtractNpcapFile('vendor-npcap.exe') then
      Reason := '无法解出包内 Npcap 安装文件。'
    else begin
      Code := RunHelper('Verify', ExpandConstant('{tmp}\vendor-npcap.exe'));
      BundledDriverReady := Code = 0;
      case Code of
        0: Reason := '';
        20: Reason := '包内文件未通过 Npcap 原厂签名校验。';
      else
        Reason := Format('无法校验包内 Npcap 安装文件（%d）。', [Code]);
      end;
    end;
    if not BundledDriverReady then begin
      MsgBox(Reason + '请重试，或取消勾选后继续。', mbError, MB_OK);
      Result := False;
    end;
  end;
#else
  if DriverEdit <> nil then begin
    if DriverEdit.Text = '' then begin
      if (InitialDriverStatus = 10) and (RunHelper('Detect', '') = 0) then begin
        InstallBox.Checked := False;
        Exit;
      end;
      MsgBox('请选择已下载的 Npcap 安装文件，或取消勾选以跳过。', mbInformation, MB_OK);
      Result := False;
    end;
  end;
#endif
end;

function PrepareNpcap: String;
var
  FileName: String;
  Code: Integer;
begin
  Result := '';
  if WizardSilent or (not InstallBox.Checked) or DriverDone then Exit;
  if (InitialDriverStatus = 10) and (RunHelper('Detect', '') = 0) then Exit;
#if Driver == ""
  FileName := ExpandConstant('{tmp}\selected-npcap.exe');
  if not CopyFile(DriverEdit.Text, FileName, False) then begin
    Result := '无法读取选中的 Npcap 安装文件。';
    Exit;
  end;
#else
  FileName := ExpandConstant('{tmp}\vendor-npcap.exe');
#endif
  Code := RunHelper('Install', FileName);
  case Code of
    0: begin
      Code := RunHelper('Detect', '');
      DriverDone := Code = 0;
      case Code of
        0: Result := '';
        10: Result := '安装向导已结束，但尚未检测到 Npcap。';
        11: Result := 'Npcap 驱动服务已禁用。';
      else
        Result := Format('无法确认 Npcap 安装状态（%d）。', [Code]);
      end;
    end;
    3010: begin DriverDone := True; RebootRequired := True; end;
    20: Result := '文件未通过 Npcap 原厂签名校验。';
    1, 1223: Result := 'Npcap 安装已取消。';
  else
    Result := Format('Npcap 安装未完成（%d）。', [Code]);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := CheckInstallTarget;
  if Result <> '' then Exit;
  NpcapFailure := PrepareNpcap;
  if NpcapFailure <> '' then
    NpcapFailure := NpcapFailure + #13#10 +
      '点“上一步”返回后可重试，也可取消勾选 Npcap 继续安装工具包。';
  Result := NpcapFailure;
  if Result = '' then Result := PrepareInstallProgram;
end;

function NeedRestart: Boolean;
begin
  Result := RebootRequired;
end;
