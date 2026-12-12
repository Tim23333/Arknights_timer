"""Build an interactive Windows QA fixture for the production Npcap wizard pages."""

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"

# The output is a disposable wizard with a text payload. It never runs a driver.
SETUP = r"""#define Driver "fixture"
#define AppName "Npcap 向导回归测试"
#define AppVersion "1.0.0"
#define ProductId "NpcapWizardRecoveryFixture"
[Setup]
AppId=NpcapWizardRecoveryFixture
AppName=Npcap 向导回归测试
AppVersion=1
DefaultDirName={tmp}\NpcapWizardQA
DisableDirPage=no
DisableProgramGroupPage=yes
Uninstallable=no
PrivilegesRequired=lowest
CloseApplications=no
RestartApplications=no
OutputBaseFilename=NpcapWizard-QA
[Languages]
Name: "zhcn"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"
[Files]
Source: "npcap-dependency.ps1"; Flags: dontcopy
Source: "install-program.ps1"; Flags: dontcopy
Source: "app-test.txt"; DestName: "flat-4.0.0.sha256.gz"; Flags: dontcopy
Source: "app-test.txt"; DestName: "vendor-npcap.exe"; Flags: dontcopy
Source: "app-test.txt"; DestDir: "{app}"
"""

HELPER = r"""param([string]$Action, [string]$InstallerPath)
$attempt = Join-Path $PSScriptRoot 'npcap-qa-attempt'
switch ($Action) {
    'Detect' {
        if (Test-Path -LiteralPath $attempt) { exit ([int]$env:NPCAP_QA_DETECT_AFTER) }
        exit ([int]$env:NPCAP_QA_DETECT_BEFORE)
    }
    'Verify' { exit ([int]$env:NPCAP_QA_VERIFY_RESULT) }
    'Install' {
        if (Test-Path -LiteralPath $attempt) { exit 0 }
        [IO.File]::WriteAllText($attempt, 'attempted')
        exit ([int]$env:NPCAP_QA_FIRST_RESULT)
    }
    default { exit 99 }
}
"""


def build(compiler: Path, destination: Path) -> None:
    script = (PACKAGING / "windows.iss").read_text(encoding="utf-8-sig")
    _, code = script.split("\n[Code]\n")
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        stage = Path(scratch)
        shutil.copy(PACKAGING / "ChineseSimplified.isl", stage)
        # This text-only wizard has no packaged backend or program transaction.
        layout = (PACKAGING / "installed-layout.iss").read_text(encoding="utf-8-sig")
        setup_pages, _ = layout.split("procedure RunDataMaintenance(", 1)
        (stage / "installed-layout.iss").write_text(setup_pages, encoding="utf-8-sig")
        (stage / "install-program.ps1").write_text("exit 0", encoding="ascii")
        (stage / "app-test.txt").write_text("Npcap wizard QA", encoding="ascii")
        (stage / "npcap-dependency.ps1").write_text(HELPER, encoding="utf-8-sig")
        source = stage / "fixture.iss"
        source.write_text(SETUP + "\n[Code]\n" + code, encoding="utf-8-sig")
        subprocess.run([str(compiler), "/Q", f"/O{destination}", str(source)], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.iscc.resolve(strict=True), args.output.resolve())
