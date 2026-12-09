#include "uninstall-handles.iss"

var
  InstalledShortcutDigest, RegisteredMarker, RegisteredMarkerId, RegisteredLauncherId,
  RegisteredShortcut, RegisteredShortcutId, PayloadRoot: String;
  Rows, Folders, Receipts, Kept: TStringList;
  Ancestors, UninstallerParents, FolderHandles: TPins;
  ManifestHandle, InventoryHandle: THandle;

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

function InitializeUninstall: Boolean;
begin
  Rows := TStringList.Create;
  Folders := TStringList.Create;
  Receipts := TStringList.Create;
  Kept := TStringList.Create;
  Result := False;
  try
    PrepareUninstall;
    Result := True;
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
