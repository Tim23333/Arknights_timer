const
  ReadAttributes = $80;
  ReadDirectory = 1;
  DeleteAccess = $10000;
  ReadFileAccess = $80000000;
  ShareRead = 1;
  ShareAll = 7;
  OpenExisting = 3;
  OpenReparseAndBackup = $02200000;

type
  TFileIdentity = record
    Attributes, CreatedLow, CreatedHigh, AccessLow, AccessHigh, WriteLow, WriteHigh,
    Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow: LongWord;
  end;
  TPins = array of THandle;

function OpenObject(Name: String; Access, Share: LongWord; Security: THandle;
  Mode, Flags: LongWord; Template: THandle): THandle;
  external 'CreateFileW@kernel32.dll stdcall';
function InspectObject(H: THandle; var Info: TFileIdentity): Boolean;
  external 'GetFileInformationByHandle@kernel32.dll stdcall';
function SetDisposition(H: THandle; Kind: LongWord; var DeleteFlag: Byte; Size: LongWord): Boolean;
  external 'SetFileInformationByHandle@kernel32.dll stdcall';
function CloseObject(H: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

procedure ReleaseObject(var H: THandle);
begin
  if H <> 0 then CloseObject(H);
  H := 0;
end;

{ Parents are pinned first. OPEN_REPARSE_POINT applies to the final component. }
function OpenChecked(const Path: String; Directory: Boolean; Access, Share: LongWord;
  var Identity: String; MissingOK: Boolean): THandle;
var
  H: THandle;
  Info: TFileIdentity;
  Error: LongWord;
begin
  Result := 0;
  if (Length(Path) < 3) or (Copy(Path, 2, 2) <> ':\') then RaiseException('无效的本地路径：' + Path);
  H := OpenObject('\\?\' + Path, Access, Share, 0, OpenExisting, OpenReparseAndBackup, 0);
  if H = THandle(-1) then begin
    Error := DLLGetLastError;
    if MissingOK and ((Error = 2) or (Error = 3)) then Exit;
    RaiseException(Path + ' — ' + SysErrorMessage(Error));
  end;
  try
    if not InspectObject(H, Info) then RaiseException(Path + ' — 无法读取文件标识');
    if (Info.Attributes and $400) <> 0 then RaiseException(Path + ' — 指向其他位置的链接或重解析点');
    if (((Info.Attributes and $10) <> 0) <> Directory) then RaiseException(Path + ' — 对象类型已改变');
    Identity := Format('%.8x%.8x%.8x', [Info.Volume, Info.IndexHigh, Info.IndexLow]);
    Result := H;
  except
    CloseObject(H);
    RaiseException(GetExceptionMessage);
  end;
end;

procedure ReleasePins(var Pins: TPins);
var I: Integer;
begin
  for I := GetArrayLength(Pins) - 1 downto 0 do ReleaseObject(Pins[I]);
  SetArrayLength(Pins, 0);
end;

{ Keep each directory stationary and prevent it from being turned into a junction. }
procedure PinAncestors(const Path: String; var Pins: TPins);
var
  Parent, Identity: String;
  N: Integer;
  Share: LongWord;
begin
  Parent := ExtractFileDir(Path);
  Share := ShareRead;
  if (Parent <> Path) and (Parent <> '') then PinAncestors(Parent, Pins)
  else Share := ShareAll;  { volume root }
  N := GetArrayLength(Pins);
  SetArrayLength(Pins, N + 1);
  Pins[N] := OpenChecked(Path, True, ReadDirectory, Share, Identity, False);
end;

procedure DeleteOpened(H: THandle; const Path: String);
var
  Flag: Byte;
  Error: LongWord;
begin
  Flag := 1;
  if not SetDisposition(H, 4, Flag, SizeOf(Flag)) then begin
    Error := DLLGetLastError;
    if Error = 145 then RaiseException(Path + ' — 目录中仍有文件');
    RaiseException(Path + ' — ' + SysErrorMessage(Error));
  end;
end;
