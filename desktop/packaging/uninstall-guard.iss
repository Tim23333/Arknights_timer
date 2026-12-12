#include "uninstall-handles.iss"

var
  InstalledShortcutDigest, RegisteredMarker, RegisteredMarkerId, RegisteredLauncherId,
  RegisteredShortcut, RegisteredShortcutId, PayloadRoot: String;
  Rows, Folders, Receipts, Kept: TStringList;
  Ancestors, UninstallerParents, FolderHandles: TPins;
  ManifestHandle, InventoryHandle: THandle;
  DeleteUserData: Boolean;

function ShortcutPath: String;
begin
  Result := ExpandConstant('{autoprograms}\{#AppName}.lnk');
end;

function CanWriteShortcut: Boolean;
var
  Pins: TPins;
  H: THandle;
  Digest, Identity: String;
  Stream: THandleStream;
begin
  Result := False;
  try
    try
      PinAncestors(ExtractFileDir(ShortcutPath), Pins);
      H := OpenChecked(ShortcutPath, False, ReadFileAccess, ShareRead, Identity, True);
      if H = 0 then begin Result := True; Exit; end;
      try
        Stream := THandleStream.Create(H);
        try
          Result := RegQueryStringValue(HKCU64, ProductKey, 'BreezeShortcutSHA256', Digest) and
            SameText(GetSHA256OfStream(Stream), Digest);
        finally Stream.Free; end;
      finally ReleaseObject(H); end;
    except Log(GetExceptionMessage); end;
  finally ReleasePins(Pins); end;
end;

procedure RememberShortcut;
begin
  InstalledShortcutDigest := GetSHA256OfFile(ShortcutPath);
end;

procedure AddFolder(const Folder: String);
begin
  if Folders.IndexOf(Folder) >= 0 then Exit;
  if not SamePath(Folder, PayloadRoot) then AddFolder(ExtractFileDir(Folder));
  Folders.Add(Folder);
end;

procedure ReadPackageManifest(H: THandle);
var
  Stream: THandleStream;
  Bytes: AnsiString;
  I: Integer;
  Name, Path, Prefix: String;
begin
  Stream := THandleStream.Create(H);
  try
    if not SameText(GetSHA256OfStream(Stream), '{#ManifestHash}') then
      RaiseException('程序清单与安装包不一致，请使用同版安装包修复。');
    Stream.Position := 0;
    SetLength(Bytes, Stream.Size);
    Stream.ReadBuffer(Bytes, Length(Bytes));
  finally Stream.Free; end;
  Rows.Text := Utf8Decode(Bytes);
  Prefix := AddBackslash(PayloadRoot);
  AddFolder(PayloadRoot);
  for I := 0 to Rows.Count - 1 do begin
    if Pos(#9, Rows[I]) <> 65 then RaiseException('无效的程序文件清单。');
    Name := Copy(Rows[I], 66, Length(Rows[I]));
    StringChangeEx(Name, '/', '\', True);
    Path := ExpandFileName(Prefix + Name);
    if (Name = '') or (Pos(':', Name) <> 0) or (Path <> Prefix + Name) or
      not SameText(Copy(Path, 1, Length(Prefix)), Prefix) then RaiseException('程序路径超出安装范围。');
    Rows[I] := Copy(Rows[I], 1, 65) + Path;
    AddFolder(ExtractFileDir(Path));
  end;
end;

procedure StoreValue(const Name, Value: String);
begin
  if not RegWriteStringValue(HKCU64, ProductKey, Name, Value) then
    RaiseException('无法登记卸载信息：' + Name);
end;

function ObjectId(const Path: String; Directory: Boolean): String;
var H: THandle;
begin
  H := OpenChecked(Path, Directory, ReadAttributes, ShareAll, Result, False);
  ReleaseObject(H);
end;

{ This sidecar binds the signed-off path order to the objects installed on this
  volume. The original package manifest remains byte-for-byte reproducible. }
function SaveInventory: String;
var
  H: THandle;
  Stream: THandleStream;
  Bytes: AnsiString;
begin
  H := OpenObject('\\?\' + PayloadRoot + '\installed-objects.tsv',
    $C0000000, 0, 0, 1, $80, 0);  { CREATE_NEW }
  if H = THandle(-1) then RaiseException('无法创建程序文件标识清单。');
  try
    Stream := THandleStream.Create(H);
    try
      Bytes := Utf8Encode(Receipts.Text);
      Stream.WriteBuffer(Bytes, Length(Bytes));
      Result := GetSHA256OfString(Bytes);
    finally Stream.Free; end;
  finally ReleaseObject(H); end;
end;

<event('CurStepChanged')>
procedure RecordUninstallOwnership(Step: TSetupStep);
var
  H: THandle;
  I: Integer;
  Id, Root: String;
begin
  if Step <> ssPostInstall then Exit;
  Root := ExpandConstant('{app}');
  PayloadRoot := AddBackslash(Root) + 'app';
  Rows := TStringList.Create;
  Folders := TStringList.Create;
  Receipts := TStringList.Create;
  try
    H := OpenChecked(PayloadRoot + '\installed-files.tsv', False, ReadFileAccess, ShareRead, Id, False);
    try ReadPackageManifest(H); finally ReleaseObject(H); end;
    StoreValue('BreezeRootId', ObjectId(Root, True));
    StoreValue('BreezeAppId', ObjectId(PayloadRoot, True));
    for I := 0 to Folders.Count - 1 do
      Receipts.Add(ObjectId(Folders[I], True));
    for I := 0 to Rows.Count - 1 do
      Receipts.Add(ObjectId(Copy(Rows[I], 66, Length(Rows[I])), False));
    StoreValue('BreezeLauncherId', ObjectId(Root + '\{#AppName}.exe', False));
    Id := SaveInventory;
    if not SetIniString('Install', 'ObjectListSHA256', Id, PayloadRoot + '\breeze-installed.ini') then
      RaiseException('无法记录程序文件标识清单摘要。');
    StoreValue('BreezeObjectListSHA256', Id);
    StoreValue('BreezeManifestId', ObjectId(PayloadRoot + '\installed-files.tsv', False));
    StoreValue('BreezeInventoryId', ObjectId(PayloadRoot + '\installed-objects.tsv', False));
    StoreValue('BreezeMarkerId', ObjectId(PayloadRoot + '\breeze-installed.ini', False));
    StoreValue('BreezeMarkerSHA256', GetSHA256OfFile(PayloadRoot + '\breeze-installed.ini'));
    if InstalledShortcutDigest <> '' then begin
      StoreValue('BreezeShortcutId', ObjectId(ShortcutPath, False));
      StoreValue('BreezeShortcutSHA256', InstalledShortcutDigest);
    end;
  finally Receipts.Free; Folders.Free; Rows.Free; end;
end;

function RequiredValue(const Name: String): String;
begin
  if not RegQueryStringValue(HKCU64, ProductKey, Name, Result) or (Result = '') then
    RaiseException('缺少安装登记，请使用同版安装包修复。');
end;

procedure Retain(const Reason: String);
begin
  Log('保留：' + Reason);
  Kept.Add(Reason);
end;

function OpenFolder(Index: Integer; Mandatory: Boolean; const Expected: String): THandle;
var Id: String;
begin
  Result := OpenChecked(Folders[Index], True, ReadDirectory or DeleteAccess, ShareRead, Id, not Mandatory);
  if Result = 0 then Exit;
  if Id <> Expected then begin
    ReleaseObject(Result);
    RaiseException(Folders[Index] + ' — 已更换为其他目录');
  end;
end;

procedure PrepareUninstall;
var
  Root, Path, Id, Registered: String;
  H: THandle;
  Stream: THandleStream;
  Bytes: AnsiString;
begin
  Root := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  if (Length(Root) <= 3) or (Copy(Root, 1, 2) = '\\') or
    not SamePath(Root, RequiredValue('InstallLocation')) then RaiseException('无法确认工具包的安装目录。');
  Path := ExpandConstant('{uninstallexe}');
  Registered := RemoveQuotes(RequiredValue('UninstallString'));
  if not SamePath(Path, Registered) then RaiseException('卸载程序与登记位置不一致。');
  PinAncestors(Root, Ancestors);
  H := OpenChecked(Root, True, ReadAttributes, ShareAll, Id, False);
  ReleaseObject(H);
  if Id <> RequiredValue('BreezeRootId') then RaiseException('安装目录已被替换。');
  if not SamePath(ExtractFileDir(Path), Root) then begin
    if not SamePath(ExtractFileDir(Path), AddBackslash(Root) + 'uninstall') then
      RaiseException('卸载程序目录异常。');
    SetArrayLength(UninstallerParents, 1);
    UninstallerParents[0] := OpenChecked(ExtractFileDir(Path), True, ReadDirectory, ShareRead, Id, False);
  end;
  H := OpenChecked(Path, False, ReadAttributes, ShareAll, Id, False);
  ReleaseObject(H);
  H := OpenChecked(ChangeFileExt(Path, '.dat'), False, ReadAttributes, ShareAll, Id, False);
  ReleaseObject(H);
  RegisteredMarker := RequiredValue('BreezeMarkerSHA256');
  RegisteredMarkerId := RequiredValue('BreezeMarkerId');
  RegisteredLauncherId := RequiredValue('BreezeLauncherId');
  RegQueryStringValue(HKCU64, ProductKey, 'BreezeShortcutSHA256', RegisteredShortcut);
  RegQueryStringValue(HKCU64, ProductKey, 'BreezeShortcutId', RegisteredShortcutId);
  PayloadRoot := AddBackslash(Root) + 'app';
  AddFolder(PayloadRoot);
  SetArrayLength(FolderHandles, 1);
  FolderHandles[0] := OpenFolder(0, True, RequiredValue('BreezeAppId'));
  ManifestHandle := OpenChecked(PayloadRoot + '\installed-files.tsv', False,
    ReadFileAccess or DeleteAccess, ShareRead, Id, False);
  if Id <> RequiredValue('BreezeManifestId') then RaiseException('程序清单已被替换，请使用同版安装包修复。');
  ReadPackageManifest(ManifestHandle);
  InventoryHandle := OpenChecked(PayloadRoot + '\installed-objects.tsv', False,
    ReadFileAccess or DeleteAccess, ShareRead, Id, False);
  if Id <> RequiredValue('BreezeInventoryId') then RaiseException('文件标识清单已被替换，请使用同版安装包修复。');
  Stream := THandleStream.Create(InventoryHandle);
  try
    if not SameText(GetSHA256OfStream(Stream), RequiredValue('BreezeObjectListSHA256')) then
      RaiseException('程序文件标识清单已改变，请使用同版安装包修复。');
    Stream.Position := 0;
    SetLength(Bytes, Stream.Size);
    Stream.ReadBuffer(Bytes, Length(Bytes));
    Receipts.Text := Utf8Decode(Bytes);
    if Receipts.Count <> Folders.Count + Rows.Count then RaiseException('程序文件标识清单不完整。');
  finally Stream.Free; end;
  SetArrayLength(FolderHandles, Folders.Count);
end;

function ChooseUninstallData: Boolean;
var
  Form: TSetupForm;
  Details: TNewStaticText;
  Choice: TNewCheckBox;
  ContinueButton, CancelButton: TNewButton;
begin
  Result := True;
  if UninstallSilent then Exit;
  Form := CreateCustomForm(ScaleX(470), ScaleY(165), False, False);
  try
    Form.Caption := '卸载微风的工具包';
    Details := TNewStaticText.Create(Form);
    Details.Parent := Form;
    Details.AutoSize := False;
    Details.WordWrap := True;
    Details.SetBounds(ScaleX(16), ScaleY(16), Form.ClientWidth - ScaleX(32), ScaleY(52));
    Details.Caption := '默认保留设置、战报、草稿和素材，供重新安装后继续使用。勾选后会删除工具包管理的数据，包括已登记的迁移目录和工具包管理的导出文件。';
    Choice := TNewCheckBox.Create(Form);
    Choice.Parent := Form;
    Choice.SetBounds(ScaleX(16), ScaleY(72), Form.ClientWidth - ScaleX(32), ScaleY(24));
    Choice.Caption := '同时删除工具包数据';
    Choice.Checked := False;
    ContinueButton := TNewButton.Create(Form);
    ContinueButton.Parent := Form;
    ContinueButton.Caption := '继续卸载';
    ContinueButton.SetBounds(Form.ClientWidth - ScaleX(192), Form.ClientHeight - ScaleY(42), ScaleX(82), ScaleY(26));
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;
    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := '取消';
    CancelButton.SetBounds(Form.ClientWidth - ScaleX(98), Form.ClientHeight - ScaleY(42), ScaleX(82), ScaleY(26));
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    Result := Form.ShowModal = mrOk;
    DeleteUserData := Result and Choice.Checked;
  finally Form.Free; end;
end;

function InitializeUninstall: Boolean;
begin
  Rows := TStringList.Create;
  Folders := TStringList.Create;
  Receipts := TStringList.Create;
  Kept := TStringList.Create;
  Result := False;
  try
    PrepareUninstall;
    Result := ChooseUninstallData;
  except
    Log(GetExceptionMessage);
    SuppressibleMsgBox('已停止卸载。' + #13#10 + GetExceptionMessage, mbError, MB_OK, IDOK);
  end;
end;

procedure DisposeFile(const Path, Digest, ExpectedId: String);
var
  H: THandle;
  Id: String;
  Stream: THandleStream;
begin
  try
    H := OpenChecked(Path, False, ReadFileAccess or DeleteAccess, ShareRead, Id, True);
    if H = 0 then Exit;
    try
      if (ExpectedId <> '') and (ExpectedId <> Id) then begin
        Retain(Path + ' — 已替换为其他文件');
        Exit;
      end;
      Stream := THandleStream.Create(H);
      try
        if not SameText(GetSHA256OfStream(Stream), Digest) then begin
          Retain(Path + ' — 文件内容已改变');
          Exit;
        end;
      finally Stream.Free; end;
      DeleteOpened(H, Path);
    finally ReleaseObject(H); end;
  except Retain(GetExceptionMessage); end;
end;

function MaintenanceCode(const Path: String): Boolean;
var Ext: String;
begin
  Ext := Lowercase(ExtractFileExt(Path));
  Result := (Ext = '.exe') or (Ext = '.dll') or (Ext = '.pyd') or
    (Ext = '.py') or (Ext = '.pyc') or (Ext = '.pyo') or (Ext = '.pth') or
    (Ext = '.zip') or (Ext = '.pyz') or (Ext = '.manifest');
end;

procedure CheckMaintenanceDirectory(const Folder: String; Files: TStringList);
var Search: TFindRec;
    Path: String;
begin
  if not FindFirst(AddBackslash(Folder) + '*', Search) then
    RaiseException('无法核对数据清理程序目录：' + Folder);
  try
    repeat
      if (Search.Name <> '.') and (Search.Name <> '..') then begin
        Path := AddBackslash(Folder) + Search.Name;
        if (((Search.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and (Folders.IndexOf(Path) < 0)) or
          (((Search.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0) and (Files.IndexOf(Path) < 0)) then
          RaiseException('数据清理程序目录包含未登记项目：' + Path);
      end;
    until not FindNext(Search);
  finally FindClose(Search); end;
end;

procedure PinMaintenanceRuntime(const ProgramPath: String; var Handles: TPins);
var
  I, Parent, N: Integer;
  Folder, Prefix, Path, Id: String;
  Files: TStringList;
  HasProgram: Boolean;
  Stream: THandleStream;
begin
  Folder := ExtractFileDir(ProgramPath);
  Prefix := AddBackslash(Folder);
  Files := TStringList.Create;
  Files.Sorted := True;
  HasProgram := False;
  try
    for I := 0 to Rows.Count - 1 do begin
      Path := Copy(Rows[I], 66, Length(Rows[I]));
      if not SameText(Copy(Path, 1, Length(Prefix)), Prefix) then Continue;
      Files.Add(Path);
      if not MaintenanceCode(Path) then Continue;
      if SamePath(ProgramPath, Path) then HasProgram := True;
      Parent := Folders.IndexOf(ExtractFileDir(Path));
      if (Parent < 0) or (FolderHandles[Parent] = 0) then
        RaiseException('无法确认数据清理程序目录：' + ExtractFileDir(Path));
      N := GetArrayLength(Handles);
      SetArrayLength(Handles, N + 1);
      Handles[N] := OpenChecked(Path, False, ReadFileAccess, ShareRead, Id, False);
      if Id <> Receipts[Folders.Count + I] then RaiseException('数据清理程序文件已被替换：' + Path);
      Stream := THandleStream.Create(Handles[N]);
      try
        if not SameText(GetSHA256OfStream(Stream), Copy(Rows[I], 1, 64)) then
          RaiseException('数据清理程序文件已被修改：' + Path);
      finally Stream.Free; end;
    end;
    if not HasProgram then RaiseException('安装清单缺少数据清理程序。');
    for I := 0 to Folders.Count - 1 do
      if SamePath(Folder, Folders[I]) or SameText(Copy(Folders[I], 1, Length(Prefix)), Prefix) then begin
        if FolderHandles[I] = 0 then RaiseException('无法确认数据清理程序目录：' + Folders[I]);
        CheckMaintenanceDirectory(Folders[I], Files);
      end;
  finally Files.Free; end;
end;

procedure CleanOwnedData;
var
  Code: Integer;
  Root, ProgramPath, Data, Id, Reason: String;
  DataHandle: THandle;
  RuntimeHandles: TPins;
begin
  if not DeleteUserData then Exit;
  Root := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  ProgramPath := PayloadRoot + '\resources\backend\breeze-backend.exe';
  Data := Root + '\data';
  DataHandle := 0;
  try
    PinMaintenanceRuntime(ProgramPath, RuntimeHandles);
    DataHandle := OpenChecked(Data, True, ReadDirectory or DeleteAccess, ShareRead, Id, True);
    if not ExecAndLogOutput(ProgramPath, '--install-maintenance uninstall-data --install-root "' + Root + '"',
      ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, Code, nil) then
      RaiseException(Format('无法启动数据清理程序（Windows %d）：%s', [Code, SysErrorMessage(Code)]));
    if Code <> 0 then begin
      case Code of
        2: Reason := '数据归属或维护记录无法核对。';
        3: Reason := '数据目录正在使用，请关闭工具包后重试。';
        4: Reason := '无法读写工具包数据，请检查文件权限后重试。';
        else Reason := '数据清理程序异常退出。';
      end;
      RaiseException(Format('工具包数据清理未完成（退出码 %d）。%s', [Code, Reason]));
    end;
    try
      if DataHandle = 0 then DataHandle := OpenChecked(Data, True, ReadDirectory or DeleteAccess, ShareRead, Id, True);
      if DataHandle <> 0 then begin
        DisposeFile(Data + '\.breeze-data-owner.lock', GetSHA256OfString(#0), '');
        DeleteOpened(DataHandle, Data);
      end;
    except Retain(GetExceptionMessage); end;
  finally ReleaseObject(DataHandle); ReleasePins(RuntimeHandles); end;
end;

procedure CleanOwnedFiles;
var
  I, Parent: Integer;
  Path: String;
  ShortcutPins: TPins;
begin
  for I := 1 to Folders.Count - 1 do begin
    Parent := Folders.IndexOf(ExtractFileDir(Folders[I]));
    if FolderHandles[Parent] <> 0 then
      try FolderHandles[I] := OpenFolder(I, False, Receipts[I]); except Retain(GetExceptionMessage); end;
  end;
  try
    CleanOwnedData;
  except
    Log('卸载中止，数据清理未完成：' + GetExceptionMessage);
    SuppressibleMsgBox('卸载已停止，程序文件仍可用于重试。' + #13#10 +
      GetExceptionMessage, mbError, MB_OK, IDOK);
    Abort;
  end;
  for I := 0 to Rows.Count - 1 do begin
    Path := Copy(Rows[I], 66, Length(Rows[I]));
    Parent := Folders.IndexOf(ExtractFileDir(Path));
    if FolderHandles[Parent] <> 0 then DisposeFile(Path, Copy(Rows[I], 1, 64), Receipts[Folders.Count + I]);
  end;
  DisposeFile(ExpandConstant('{app}\{#AppName}.exe'), '{#LauncherHash}', RegisteredLauncherId);
  DisposeFile(PayloadRoot + '\breeze-installed.ini', RegisteredMarker, RegisteredMarkerId);
  try DeleteOpened(InventoryHandle, PayloadRoot + '\installed-objects.tsv'); except Retain(GetExceptionMessage); end;
  ReleaseObject(InventoryHandle);
  try DeleteOpened(ManifestHandle, PayloadRoot + '\installed-files.tsv'); except Retain(GetExceptionMessage); end;
  ReleaseObject(ManifestHandle);
  for I := Folders.Count - 1 downto 0 do
    if FolderHandles[I] <> 0 then begin
      try DeleteOpened(FolderHandles[I], Folders[I]); except Retain(GetExceptionMessage); end;
      ReleaseObject(FolderHandles[I]);
    end;
  if (RegisteredShortcut <> '') and (RegisteredShortcutId = '') then
    Retain(ShortcutPath + ' — 无法确认快捷方式归属')
  else if RegisteredShortcut <> '' then
    try
      try
        PinAncestors(ExtractFileDir(ShortcutPath), ShortcutPins);
        DisposeFile(ShortcutPath, RegisteredShortcut, RegisteredShortcutId);
      except Retain(GetExceptionMessage); end;
    finally ReleasePins(ShortcutPins); end;
end;

procedure ShowRetainedItems;
var
  Form: TSetupForm;
  Memo: TNewMemo;
  Button: TNewButton;
begin
  if (Kept.Count = 0) or UninstallSilent then Exit;
  Form := CreateCustomForm(ScaleX(580), ScaleY(290), False, False);
  try
    Form.Caption := '卸载完成 · 以下项目已保留';
    Form.ClientWidth := ScaleX(580);
    Form.ClientHeight := ScaleY(290);
    Memo := TNewMemo.Create(Form);
    Memo.Parent := Form;
    Memo.SetBounds(ScaleX(12), ScaleY(12), Form.ClientWidth - ScaleX(24), Form.ClientHeight - ScaleY(64));
    Memo.ReadOnly := True;
    Memo.ScrollBars := ssVertical;
    Memo.Lines.Assign(Kept);
    Button := TNewButton.Create(Form);
    Button.Parent := Form;
    Button.Caption := '关闭';
    Button.SetBounds(Form.ClientWidth - ScaleX(92), Form.ClientHeight - ScaleY(38), ScaleX(80), ScaleY(26));
    Button.ModalResult := mrOk;
    Button.Default := True;
    Button.Cancel := True;
    Form.ShowModal;
  finally Form.Free; end;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then CleanOwnedFiles;
  if Step = usPostUninstall then ShowRetainedItems;
end;

procedure DeinitializeUninstall;
begin
  ReleaseObject(ManifestHandle);
  ReleaseObject(InventoryHandle);
  ReleasePins(FolderHandles);
  ReleasePins(UninstallerParents);
  ReleasePins(Ancestors);
  Kept.Free; Receipts.Free; Folders.Free; Rows.Free;
end;
