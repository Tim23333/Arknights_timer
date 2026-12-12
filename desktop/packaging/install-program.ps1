param(
    [Parameter(Mandatory)][ValidateSet('describe', 'prepare', 'stage', 'publish', 'finish', 'recover', 'rollback')][string]$Action,
    [Parameter(Mandatory)][ValidateSet('new', 'flat', 'structured')][string]$Layout,
    [Parameter(Mandatory)][string]$InstallRoot,
    [string]$InfoFile,
    [ValidatePattern('^[A-Za-z0-9-]{1,64}$')][string]$ProductId = '72071201-7851-4EE4-964B-CB19BAEA997F'
)
$ErrorActionPreference = 'Stop'

function Assert-OrdinaryPath([string]$Path) {
    for ($part = $Path; $part; $part = [IO.Path]::GetDirectoryName($part)) {
        try { $attr = [IO.File]::GetAttributes($part) }
        catch [IO.FileNotFoundException] { continue }
        catch [IO.DirectoryNotFoundException] { continue }
        if (($attr -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Linked path: $part" }
    }
}

function Remove-RecordedFiles([string]$Base, [IO.StreamReader]$Reader) {
    $prefix = $Base + [IO.Path]::DirectorySeparatorChar
    $directories = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        while ($null -ne ($row = $Reader.ReadLine())) {
            $fields = $row -split "`t", 2
            if ($fields.Count -ne 2 -or $fields[0] -notmatch '^[0-9a-f]{64}$' -or
                $fields[1] -match '[:\\<>|?*"\x00-\x1f]|(?:^|/)(?:\.{0,2})(?:/|$)|[. ](?:/|$)' -or
                $fields[1] -match '(?:^|/)(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³])(?:\.|/|$)') {
                throw 'Invalid installer file list.'
            }
            $file = [IO.Path]::GetFullPath([IO.Path]::Combine($Base, $fields[1]))
            if (!$file.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Path outside payload.' }
            if (![IO.File]::Exists($file)) { continue }
            Assert-OrdinaryPath $file
            $stream = [IO.File]::OpenRead($file)
            try { $digest = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '') }
            finally { $stream.Dispose() }
            if ($digest -ne $fields[0]) { continue }
            [IO.File]::Delete($file)
            for ($dir = [IO.Path]::GetDirectoryName($file); $dir -ne $Base; $dir = [IO.Path]::GetDirectoryName($dir)) {
                [void]$directories.Add($dir)
            }
        }
    } finally { $hash.Dispose() }
    foreach ($dir in ($directories | Sort-Object Length -Descending)) {
        if ([IO.Directory]::Exists($dir) -and ![IO.Directory]::GetFileSystemEntries($dir).Length) {
            [IO.Directory]::Delete($dir)
        }
    }
}

try {
    $root = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\')
    if (!$root -or $root.Length -le 3 -or $root.StartsWith('\\')) { throw 'Invalid installation root.' }
    Assert-OrdinaryPath $root
    $app = Join-Path $root app
    $previous = Join-Path $root '.breeze-previous-app'
    $launcher = Join-Path $root '微风的工具包.exe'
    $rollbackLauncher = Join-Path $root '.breeze-previous-launcher'
    $journal = Join-Path $root '.breeze-program-transaction'
    $keyName = "Software\BreezeToolkit\Installer\$ProductId"
    foreach ($path in @($app,$previous,$launcher,$rollbackLauncher,$journal,(Join-Path $root uninstall))) { Assert-OrdinaryPath $path }
    if ($Action -eq 'describe') {
        $data = Join-Path $root data
        $bootstrap = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'BreezeToolkit\bootstrap'
        $pointer = Join-Path $bootstrap 'data-location.json'
        if ($Layout -eq 'flat' -and ![IO.File]::Exists($pointer)) {
            $pointer = Join-Path $data 'desktop-profile\data-location.json'
        }
        $receipt = Join-Path $bootstrap 'installation.json'
        $retained = 0
        foreach ($file in @($pointer,$receipt)) {
            Assert-OrdinaryPath $file
            if (![IO.File]::Exists($file)) { continue }
            if ([IO.FileInfo]::new($file).Length -gt 65536) { throw 'Invalid location file.' }
            $info = [IO.File]::ReadAllText($file) | ConvertFrom-Json
            if ($file -eq $receipt) {
                if ($info.install -eq $root) { $retained = 1 }
            } else {
                if (!$info.current -or $info.current -match '[\x00-\x1f]' -or ![IO.Path]::IsPathRooted($info.current)) { throw 'Invalid data path.' }
                $data = [IO.Path]::GetFullPath($info.current)
            }
        }
        [IO.File]::WriteAllText($InfoFile, "[Install]`r`nData=$data`r`nRetained=$retained`r`n", [Text.Encoding]::Unicode)
        exit 0
    }
    if ($Action -eq 'stage') {
        $source = Join-Path $PSScriptRoot 'maintenance'
        Assert-OrdinaryPath $source
        if ((Test-Path -LiteralPath $app) -or ![IO.File]::Exists($journal)) { throw 'Expected a prepared installation.' }
        $target = Join-Path $app 'resources\backend'
        [void][IO.Directory]::CreateDirectory($target)
        foreach ($file in [IO.Directory]::EnumerateFiles($source, '*', 'AllDirectories')) {
            Assert-OrdinaryPath $file
            $copy = Join-Path $target $file.Substring($source.Length + 1)
            Assert-OrdinaryPath $copy
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($copy))
            [IO.File]::Copy($file, $copy, $false)
        }
        exit 0
    }
    if ($Action -eq 'recover') {
        if (![IO.File]::Exists($journal)) { exit 0 }
        if ([IO.FileInfo]::new($journal).Length -gt 96) { throw 'Invalid installation journal.' }
        $record = [IO.File]::ReadAllText($journal)
        if ($record -match '^Breeze-1 new ([0-9a-f]{32})( published)?$') {
            $nonce = $Matches[1]
            $wasPublished = $Matches.ContainsKey(2)
            $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($keyName)
            try {
                if (!$key -or $key.GetValue('PendingNew') -ne "$nonce|$root") { throw 'Unverified new installation journal.' }
            } finally { if ($key) { $key.Dispose() } }
            $Layout = 'new'
            $Action = if ($wasPublished) { 'finish' } else { 'rollback' }
        } elseif ($record -match '^Breeze-1 (flat|structured) (preparing|published)$') {
            $Layout = $Matches[1]
            $Action = if ($Matches[2] -eq 'published') { 'finish' } else { 'rollback' }
        } else { throw 'Invalid installation journal.' }
    }
    if ($Action -in @('prepare','rollback','finish')) {
        $running = Get-Process | Where-Object {
            $_.ProcessName -in @('微风的工具包','breeze-backend') -and $_.Path -and
            $_.Path.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)
        }
        if ($running) { throw 'Close the running toolkit and retry.' }
    }
    if ($Action -eq 'prepare') {
        foreach ($directory in @($root,(Join-Path $root uninstall))) {
            if ([IO.Directory]::Exists($directory)) {
                foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($directory, 'unins*')) { Assert-OrdinaryPath $entry }
            }
        }
        if ((Test-Path -LiteralPath $previous) -or (Test-Path -LiteralPath $rollbackLauncher) -or (Test-Path -LiteralPath $journal)) {
            throw 'Previous installation recovery files exist.'
        }
        if ($Layout -ne 'structured' -and (Test-Path -LiteralPath $app)) { throw 'Unexpected application directory.' }
        if ($Layout -eq 'new') {
            [void][IO.Directory]::CreateDirectory($root)
            $nonce = [Guid]::NewGuid().ToString('N')
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($keyName)
            try { $key.SetValue('PendingNew', "$nonce|$root") } finally { $key.Dispose() }
            [IO.File]::WriteAllText($journal, "Breeze-1 new $nonce")
        } else {
            [IO.File]::WriteAllText($journal, "Breeze-1 $Layout preparing")
            try {
                [IO.File]::Copy($launcher, $rollbackLauncher, $false)
                if ($Layout -eq 'structured') { [IO.Directory]::Move($app, $previous) }
            } catch {
                [IO.File]::Delete($rollbackLauncher)
                [IO.File]::Delete($journal)
                throw
            }
        }
    } elseif ($Action -eq 'publish') {
        $next = Join-Path $root ('.breeze-state-' + [Guid]::NewGuid())
        try {
            $published = if ($Layout -eq 'new') { [IO.File]::ReadAllText($journal) + ' published' } else { "Breeze-1 $Layout published" }
            [IO.File]::WriteAllText($next, $published)
            # Windows PowerShell 5 coerces $null string arguments to an empty path.
            [IO.File]::Replace($next, $journal, [System.Management.Automation.Language.NullString]::Value)
        } finally { [IO.File]::Delete($next) }
    } elseif ($Action -eq 'rollback') {
        if ($Layout -eq 'new') {
            $record = [IO.File]::ReadAllText($journal)
            if ($record -notmatch '^Breeze-1 new ([0-9a-f]{32})$') { throw 'Invalid new installation journal.' }
            $nonce = $Matches[1]
            $recoverName = '.breeze-incomplete-' + $nonce
            $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($keyName)
            try {
                $former = if ($key) { [string]$key.GetValue('RecoveredNew') } else { '' }
                if ($former -match '^(\.breeze-incomplete-[a-f0-9]{32})\|(.+)$' -and $Matches[2] -eq $root) {
                    $recoverName = $Matches[1]
                }
            } finally { if ($key) { $key.Dispose() } }
            $quarantine = Join-Path $root $recoverName
            $quarantine = Join-Path $quarantine $nonce
            Assert-OrdinaryPath $quarantine
            foreach ($item in @($app,$launcher,(Join-Path $root uninstall))) {
                if (!(Test-Path -LiteralPath $item)) { continue }
                [void][IO.Directory]::CreateDirectory($quarantine)
                $saved = Join-Path $quarantine ([IO.Path]::GetFileName($item))
                if ([IO.Directory]::Exists($item)) { [IO.Directory]::Move($item,$saved) }
                else { [IO.File]::Move($item,$saved) }
            }
            # Leave the ownership witness until the next successful install.
            # This permits retrying after a user cancelled between recovery and install.
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($keyName)
            try { $key.SetValue('RecoveredNew', "$recoverName|$root") } finally { $key.Dispose() }
        } elseif ($Layout -eq 'structured' -and [IO.Directory]::Exists($previous)) {
            if ([IO.Directory]::Exists($app)) {
                [IO.Directory]::Move($app, (Join-Path $root ('.breeze-incomplete-' + [Guid]::NewGuid())))
            }
            [IO.Directory]::Move($previous, $app)
        } elseif ($Layout -eq 'flat' -and [IO.Directory]::Exists($app) -and [IO.File]::Exists($rollbackLauncher)) {
            [IO.Directory]::Move($app, (Join-Path $root ('.breeze-incomplete-' + [Guid]::NewGuid())))
        }
        if ([IO.File]::Exists($rollbackLauncher)) {
            [IO.File]::Copy($rollbackLauncher, $launcher, $true)
            [IO.File]::Delete($rollbackLauncher)
        }
        [IO.File]::Delete($journal)
    } else {
        if ($Layout -eq 'flat') {
            $source = [IO.File]::OpenRead((Join-Path $PSScriptRoot 'flat-4.0.0.sha256.gz'))
            $gzip = [IO.Compression.GZipStream]::new($source, [IO.Compression.CompressionMode]::Decompress)
            $reader = [IO.StreamReader]::new($gzip)
            try { Remove-RecordedFiles $root $reader }
            finally { $reader.Dispose(); $gzip.Dispose(); $source.Dispose() }
        } elseif ($Layout -eq 'structured' -and [IO.Directory]::Exists($previous)) {
            $list = Join-Path $previous 'installed-files.tsv'
            Assert-OrdinaryPath $list
            if ([IO.File]::Exists($list)) {
                $reader = [IO.File]::OpenText($list)
                try { Remove-RecordedFiles $previous $reader } finally { $reader.Dispose() }
            }
            $marker = Join-Path $previous 'breeze-installed.ini'
            $objects = Join-Path $previous 'installed-objects.tsv'
            Assert-OrdinaryPath $marker
            Assert-OrdinaryPath $objects
            if ([IO.File]::Exists($objects) -and [IO.File]::Exists($marker) -and
                [IO.FileInfo]::new($marker).Length -le 4096) {
                $receipt = [IO.File]::ReadAllText($marker)
                if ($receipt -match '(?im)^ObjectListSHA256=([0-9a-f]{64})\r?$' -and
                    (Get-FileHash -LiteralPath $objects -Algorithm SHA256).Hash -eq $Matches[1]) {
                    [IO.File]::Delete($objects)
                }
            }
            [IO.File]::Delete($list)
            [IO.File]::Delete($marker)
            if ([IO.Directory]::GetFileSystemEntries($previous).Length) {
                [IO.Directory]::Move($previous, (Join-Path $root ('.breeze-preserved-' + [Guid]::NewGuid())))
            } else { [IO.Directory]::Delete($previous) }
        }
        if ([IO.File]::Exists($rollbackLauncher)) { [IO.File]::Delete($rollbackLauncher) }
        [IO.File]::Delete($journal)
        if ($Layout -eq 'new') {
            $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($keyName, $true)
            if ($key) {
                try { $key.DeleteValue('PendingNew', $false); $key.DeleteValue('RecoveredNew', $false) }
                finally { $key.Dispose() }
            }
        }
    }
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
