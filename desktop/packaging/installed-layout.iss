const
  ProductKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#ProductId}}_is1';
  PendingKey = 'Software\BreezeToolkit\Installer\{#ProductId}';
var
  InstallChoice: TInputOptionWizardPage;
  PreviousRoot, PreviousVersion, InstallLayout, ConfirmedRoot: String;
  Prepared, InstallPublished, ResetConfirmed, SourceExtracted, RecoveryChecked: Boolean;
  DataDirectoryHint: String;

function SamePath(const A, B: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(ExpandFileName(A)),
    RemoveBackslashUnlessRoot(ExpandFileName(B))) = 0;
end;

function UninstallDirectory(Param: String): String;
var
  PreviousCommand: String;
begin
  Result := ExpandConstant('{app}\uninstall');
  if RegQueryStringValue(HKCU64, ProductKey, 'UninstallString', PreviousCommand) and
     SamePath(ExtractFileDir(RemoveQuotes(PreviousCommand)), ExpandConstant('{app}')) then
    Result := ExpandConstant('{app}');
end;

procedure InitializeInstallChoice;
begin
  if not RegQueryStringValue(HKCU64, ProductKey, 'InstallLocation', PreviousRoot) then
    RegQueryStringValue(HKCU64, ProductKey, 'Inno Setup: App Path', PreviousRoot);
  RegQueryStringValue(HKCU64, ProductKey, 'DisplayVersion', PreviousVersion);
  InstallChoice := CreateInputOptionPage(wpSelectDir, '选择安装方式',
    '已有工具包或本机配置', '更新覆盖会保留配置与个人资料。', True, False);
  InstallChoice.Add('更新覆盖（保留用户数据）');
  InstallChoice.Add('完全覆盖（清除工具包管理的用户数据）');
  InstallChoice.SelectedValueIndex := 0;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = InstallChoice.ID) and (PreviousRoot = '') and
    not FileExists(ExpandConstant('{localappdata}\BreezeToolkit\bootstrap\data-location.json'));
end;

function ConfirmInstallChoice: Boolean;
begin
  ResetConfirmed := False;
  ConfirmedRoot := '';
  Result := InstallChoice.SelectedValueIndex = 0;
  if Result or WizardSilent then Exit;
  Result := MsgBox('完全覆盖将永久删除工具包管理的配置、战报、草稿、自定义素材和导出文件。' + #13#10 +
    '另存到其他位置的文件会保留。此操作无法撤销，确认完全覆盖？',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  if Result then begin
    ResetConfirmed := True;
    ConfirmedRoot := WizardDirValue;
  end;
end;

function ProgramCommand(const Action: String): Boolean;
var
  Arguments: String;
  Code: Integer;
begin
  if not SourceExtracted then begin
    ExtractTemporaryFile('install-program.ps1');
    ExtractTemporaryFile('flat-4.0.0.sha256.gz');
    SourceExtracted := True;
  end;
  Arguments := '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\install-program.ps1') + '" -Action ' + Action + ' -Layout ' + InstallLayout +
    ' -InstallRoot "' + RemoveBackslashUnlessRoot(WizardDirValue) + '" -InfoFile "' +
    ExpandConstant('{tmp}\install-info.ini') + '" -ProductId "{#ProductId}"';
  Result := ExecAndLogOutput(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
    Arguments, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Code, nil) and (Code = 0);
  Log(Format('Install program %s (%s), exit %d', [Action, InstallLayout, Code]));
end;

procedure ShowInstallDetails;
var
  Old, Info: String;
begin
  Old := PreviousVersion;
  if Old = '' then Old := '未登记';
  if FileExists(AddBackslash(WizardDirValue) + 'resources\backend\breeze-backend.exe') then
    InstallLayout := 'flat' else InstallLayout := 'new';
  Info := ExpandConstant('{tmp}\install-info.ini');
  if ProgramCommand('describe') then
    DataDirectoryHint := GetIniString('Install', 'Data', '', Info)
  else DataDirectoryHint := '无法读取定位记录，安装前将重新检查';
  InstallChoice.SubCaptionLabel.Caption := '已登记版本：' + Old + '    安装包版本：{#AppVersion}' + #13#10 +
    '安装目录：' + WizardDirValue + #13#10 + '数据目录：' + DataDirectoryHint;
  InstallChoice.SubCaptionLabel.Height := ScaleY(80);
  InstallChoice.CheckListBox.Top := ScaleY(92);
  InstallChoice.CheckListBox.Height := InstallChoice.SurfaceHeight - InstallChoice.CheckListBox.Top;
end;

function ReadVersion(const LabelText: String; var Number: Int64; var Suffix: String): Boolean;
var
  First, Last: Integer;
begin
  First := 1;
  if (Length(LabelText) > 0) and (Lowercase(Copy(LabelText,1,1)) = 'v') then Inc(First);
  Last := First;
  while (Last <= Length(LabelText)) and (Pos(Copy(LabelText,Last,1),'0123456789.') > 0) do Inc(Last);
  Suffix := Copy(LabelText,Last,Length(LabelText));
  Result := StrToVersion(Copy(LabelText, First, Last-First), Number);
end;

function NewInstallConflict(const Root: String): String;
var
  Names: TArrayOfString;
  I: Integer;
begin
  Result := '';
  Names := ['app', 'uninstall', '{#AppName}.exe', '{#AppName}.exe.config',
    '{#AppName}.exe.local', 'custom_options.json', 'enemy_adb_config.json',
    'resources\backend\breeze-backend.exe', '.breeze-program-transaction',
    '.breeze-previous-app', '.breeze-previous-launcher'];
  for I := 0 to GetArrayLength(Names) - 1 do
    if FileOrDirExists(AddBackslash(Root) + Names[I]) then begin
      Result := Names[I];
      Exit;
    end;
  if FileOrDirExists(AddBackslash(Root) + 'data') then
    if not (ProgramCommand('describe') and
      (GetIniString('Install', 'Retained', '0', ExpandConstant('{tmp}\install-info.ini')) = '1')) then
      Result := 'data';
end;

function CheckInstallTarget: String;
var
  Root, Marker, ParamMode, PendingNew, Conflict, OldSuffix, NewSuffix: String;
  OldVersion, NewVersion: Int64;
begin
  Result := '';
  ParamMode := Lowercase(ExpandConstant('{param:BREEZEMODE|update}'));
  if ParamMode <> 'update' then begin
    Result := '完全覆盖只能在安装向导中手动选择并确认。';
    Exit;
  end;
  Root := WizardDirValue;
  if (InstallChoice.SelectedValueIndex = 1) and
    (WizardSilent or not ResetConfirmed or not SamePath(Root, ConfirmedRoot)) then begin
    Result := '完全覆盖尚未确认。';
    Exit;
  end;
  InstallLayout := 'new';
  RegQueryStringValue(HKCU64, PendingKey, 'PendingNew', PendingNew);
  if (((PreviousRoot <> '') and SamePath(Root, PreviousRoot)) or
      ((Length(PendingNew) > 33) and (Copy(PendingNew,33,1) = '|') and SamePath(Copy(PendingNew,34,Length(PendingNew)), Root))) and
    FileExists(AddBackslash(Root) + '.breeze-program-transaction') and not RecoveryChecked then begin
    if not ProgramCommand('recover') then begin
      Result := '未能恢复上次安装，请关闭工具包后重试并查看安装日志。';
      Exit;
    end;
    RecoveryChecked := True;
  end;
  if (PreviousRoot <> '') and DirExists(PreviousRoot) then begin
    if not SamePath(Root, PreviousRoot) then begin
      Result := '请在原安装目录中更新工具包：' + PreviousRoot;
      Exit;
    end;
    if not (ReadVersion(PreviousVersion, OldVersion, OldSuffix) and ReadVersion('{#AppVersion}', NewVersion, NewSuffix)) then begin
      Result := '无法核验旧安装和当前安装包的版本。';
      Exit;
    end;
    if (ComparePackedVersion(OldVersion, NewVersion) > 0) or
      ((ComparePackedVersion(OldVersion, NewVersion) = 0) and (OldSuffix = '') and (NewSuffix <> '')) then begin
      Result := '本机版本 ' + PreviousVersion + ' 高于此安装包，请使用同版或更新版本。';
      Exit;
    end;
    Marker := AddBackslash(Root) + 'app\breeze-installed.ini';
    if FileExists(Marker) and (GetIniString('Install', 'ProductId', '', Marker) = '{#ProductId}') and
      (GetIniString('Install', 'Layout', '', Marker) = '1') and
      FileExists(AddBackslash(Root) + 'app\installed-files.tsv') then InstallLayout := 'structured'
    else if not DirExists(AddBackslash(Root) + 'app') and
      FileExists(AddBackslash(Root) + 'resources\backend\breeze-backend.exe') then InstallLayout := 'flat'
    else Result := '安装记录与程序文件不一致，已停止覆盖。';
    if not FileExists(AddBackslash(Root) + '{#AppName}.exe') then Result := '已登记的启动程序缺失，已停止覆盖。';
  end else begin
    Conflict := NewInstallConflict(Root);
    if Conflict <> '' then
      Result := '目标目录已有可能被工具包使用的文件或目录：' + Conflict + '。请选择其他目录或使用已登记的安装位置。';
  end;
end;

function PrepareInstallProgram: String;
begin
  Result := '';
  if Prepared then Exit;
  Prepared := ProgramCommand('prepare');
  if not Prepared then Result := '无法准备安装目录。请关闭工具包并检查目录权限、链接和上次安装恢复文件后重试。';
end;

procedure RunDataMaintenance(const Mode: String);
var
  Args: String;
  Code: Integer;
begin
  Args := '--install-maintenance ' + Mode + ' --install-root "' + RemoveBackslashUnlessRoot(WizardDirValue) + '"';
  if InstallLayout = 'flat' then Args := Args + ' --legacy';
  if not ExecAndLogOutput(ExpandConstant('{app}\app\resources\backend\breeze-backend.exe'), Args,
    ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code, nil) or (Code <> 0) then
    if InstallPublished then
      RaiseException(Format('程序已安装，用户数据清理尚未完成（%d）。请重试完全覆盖并查看安装日志。', [Code]))
    else RaiseException(Format('用户数据维护失败（%d）。安装已中止。', [Code]));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { Inno can continue after an AfterInstall exception. Abort in ssInstall
    before replacing the launcher or recording the new installation. }
  if CurStep = ssInstall then begin
    try
      ExtractTemporaryFiles('{tmp}\maintenance\*');
      if not ProgramCommand('stage') then RaiseException('无法准备数据维护程序。');
      if ResetConfirmed then RunDataMaintenance('prepare-reset')
      else RunDataMaintenance('update');
    except
      SuppressibleMsgBox(GetExceptionMessage, mbError, MB_OK, IDOK);
      Abort;
    end;
  end;
  if CurStep = ssPostInstall then begin
    InstallPublished := True;
    if Prepared and not ProgramCommand('publish') then
      RaiseException('程序已安装，写入安装事务记录失败。请查看安装日志。');
    if ResetConfirmed then RunDataMaintenance('reset');
    if Prepared and not ProgramCommand('finish') then
      SuppressibleMsgBox('新版本已安装，旧程序文件的清理尚未完成。请查看安装日志。', mbInformation, MB_OK, IDOK);
  end;
end;

procedure DeinitializeSetup;
begin
  if Prepared and not InstallPublished then ProgramCommand('rollback');
end;
