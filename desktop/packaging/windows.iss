#define AppName "微风的工具包"
#define AppVersion GetEnv("BREEZE_SETUP_VERSION")
#define AppFiles GetEnv("BREEZE_SETUP_FILES")
#define Driver GetEnv("BREEZE_SETUP_DRIVER")
[Setup]
AppId={{72071201-7851-4EE4-964B-CB19BAEA997F}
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
UninstallDisplayIcon={app}\{#AppName}.exe
OutputDir={#GetEnv("BREEZE_SETUP_OUTPUT")}
OutputBaseFilename=BreezeToolkit-{#AppVersion}-win-x64-setup
Compression=lzma2/normal
WizardStyle=modern

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"

[Files]
Source: "npcap-dependency.ps1"; Flags: dontcopy
#if Driver != ""
Source: "{#Driver}"; DestName: "vendor-npcap.exe"; Flags: dontcopy
Source: "{#Driver}"; DestDir: "{app}\resources\dependencies"; DestName: "vendor-npcap.exe"; Flags: ignoreversion
#endif
#define GameData "resources\backend\_internal\game_data"
Source: "{#AppFiles}\{#GameData}\*"; DestDir: "{app}\{#GameData}"; Flags: ignoreversion recursesubdirs createallsubdirs setntfscompression
Source: "{#AppFiles}\*"; Excludes: "\{#GameData}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Exact language packs shipped by 3.6.4 before the Simplified Chinese release.
#define RetireLocales(str Prefix, str Codes, str Ext) 'Type: files; Name: "' + Prefix + StringChange(Codes, ' ', Ext + '"' + NewLine + 'Type: files; Name: "' + Prefix) + Ext + '"'
#define QtTranslations "{app}\resources\backend\_internal\PySide6\translations\"
#emit RetireLocales('{app}\locales\', 'af am ar bg bn ca cs da de el en-GB en-US es-419 es et fa fi fil fr gu he hi hr hu id it ja kn ko lt lv ml mr ms nb nl pl pt-BR pt-PT ro ru sk sl sr sv sw ta te th tr uk ur vi zh-TW', '.pak')
#emit RetireLocales(QtTranslations + 'qtbase_', 'ar bg ca cs da de en es fa fi fr gd he hr hu it ja ka kk ko lg lv nl nn pl pt_BR ru sk sv tr uk zh_TW', '.qm')
#emit RetireLocales(QtTranslations + 'qt_', 'ar bg ca cs da de en es fa fi fr gd gl he hr hu it ja ka kk ko lg lt lv nl nn pl pt_BR pt_PT ru sk sl sv tr uk zh_TW', '.qm')
#emit RetireLocales(QtTranslations + 'qt_help_', 'ar bg ca cs da de en es fr gl hr hu it ja ka kk ko nl nn pl pt_BR ru sk sl sv tr uk zh_TW', '.qm')

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"

[Code]
var
  DriverPage: TWizardPage;
  InstallBox: TNewCheckBox;
  HintText: TNewStaticText;
  DriverEdit: TNewEdit;
  BrowseButton, WebsiteButton: TNewButton;
  PageChecked, ExistingDriver, DriverDone, RebootRequired: Boolean;
#if Driver != ""
  BundledDriverReady: Boolean;
#endif

function RunHelper(const Action, FileName: String): Integer;
var
  Args: String;
begin
  Args := '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\npcap-dependency.ps1') + '" -Action ' + Action;
  if FileName <> '' then Args := Args + ' -InstallerPath "' + FileName + '"';
  if not Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    Args, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1;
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

procedure InitializeWizard;
begin
  DriverPage := CreateCustomPage(wpSelectDir, '可选组件', '选择是否安装卫戍网卡监听所需的 Windows 驱动。');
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
  ExtractTemporaryFile('npcap-dependency.ps1');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = DriverPage.ID) and (not PageChecked) then begin
    PageChecked := True;
    ExistingDriver := RunHelper('Detect', '') = 0;
    if ExistingDriver then begin
      InstallBox.Caption := '重新安装 Npcap 网卡驱动';
      HintText.Caption := '检测到系统已有 Npcap。可以直接继续，也可以勾选后重新运行原厂安装程序。';
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID <> DriverPage.ID) or (not InstallBox.Checked) then Exit;
#if Driver != ""
  if not BundledDriverReady then begin
    ExtractTemporaryFile('vendor-npcap.exe');
    BundledDriverReady := RunHelper('Verify', ExpandConstant('{tmp}\vendor-npcap.exe')) = 0;
  end;
  if not BundledDriverReady then begin
    MsgBox('包内文件未通过 Npcap 原厂签名校验。请重新获取安装包，或取消勾选以跳过此组件。', mbError, MB_OK);
    Result := False;
  end;
#else
  if DriverEdit <> nil then begin
    if DriverEdit.Text = '' then begin
      if (not ExistingDriver) and (RunHelper('Detect', '') = 0) then begin
        InstallBox.Checked := False;
        Exit;
      end;
      MsgBox('请选择已下载的 Npcap 安装文件，或取消勾选以跳过。', mbInformation, MB_OK);
      Result := False;
    end;
  end;
#endif
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  FileName: String;
  Code: Integer;
begin
  Result := '';
  if WizardSilent or (not InstallBox.Checked) or DriverDone then Exit;
  if (not ExistingDriver) and (RunHelper('Detect', '') = 0) then Exit;
#if Driver == ""
  FileName := ExpandConstant('{tmp}\selected-npcap.exe');
  if not CopyFile(DriverEdit.Text, FileName, False) then begin
    Result := '无法读取选中的 Npcap 安装文件。请返回重新选择，或跳过。';
    Exit;
  end;
#else
  FileName := ExpandConstant('{tmp}\vendor-npcap.exe');
#endif
  Code := RunHelper('Install', FileName);
  case Code of
    0: begin
      DriverDone := RunHelper('Detect', '') = 0;
      if not DriverDone then Result := '安装向导已结束，但尚未检测到 Npcap。请重试或返回跳过。';
    end;
    3010: begin DriverDone := True; RebootRequired := True; end;
    20: Result := '文件未通过 Npcap 原厂安装程序签名校验。请返回重新选择。';
    1, 1223: Result := 'Npcap 安装已取消。可以重试，或返回跳过此组件。';
  else
    Result := Format('Npcap 安装未完成（%d）。请重试或返回跳过。', [Code]);
  end;
end;

function NeedRestart: Boolean;
begin
  Result := RebootRequired;
end;
