param(
    [Parameter(Mandatory)][ValidateSet('Detect', 'Verify', 'Install')][string]$Action,
    [string]$InstallerPath
)
$ErrorActionPreference = 'Stop'
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
try {
    if ($Action -eq 'Detect') {
        $service = Get-Service -Name npcap -ErrorAction SilentlyContinue
        $library = Join-Path ([Environment]::SystemDirectory) 'Npcap\wpcap.dll'
        if ($null -eq $service -or !(Test-Path -LiteralPath $library -PathType Leaf)) { exit 10 }
        if ($service.StartType -eq 'Disabled') { exit 11 }
        exit 0
    }

    $file = Get-Item -LiteralPath $InstallerPath
    if ($file.PSIsContainer -or $file.Extension -ne '.exe') { exit 20 }
    # Hold the verified file against writes and replacement until the child has exited.
    $stream = [IO.File]::Open($file.FullName, 'Open', 'Read', 'Read')
    try {
        $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
        if ($signature.Status -ne 'Valid') { exit 20 }
        $publisher = $signature.SignerCertificate.GetNameInfo('SimpleName', $false)
        $version = $file.VersionInfo
        if ($publisher -notin @('Nmap Software LLC', 'Insecure.Com LLC') -or
            $version.ProductName -notmatch '^Npcap(?: OEM)?$' -or
            $version.FileDescription -notmatch '^Npcap\b.*\binstaller\b') { exit 20 }
        if ($Action -eq 'Verify') { exit 0 }

        # The signed vendor installer owns its interactive EULA and elevation prompts.
        $child = Start-Process -FilePath $file.FullName -WorkingDirectory ([Environment]::SystemDirectory) -Wait -PassThru
        exit $child.ExitCode
    } finally {
        $stream.Dispose()
    }
} catch {
    $reason = $_.Exception
    while ($null -ne $reason) {
        if ($reason -is [ComponentModel.Win32Exception] -and $reason.NativeErrorCode -eq 1223) { exit 1223 }
        $reason = $reason.InnerException
    }
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 21
}
