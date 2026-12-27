$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
$work = Join-Path ([IO.Path]::GetTempPath()) ("PoGO build " + [guid]::NewGuid())
$pkg = Join-Path $work "PoGO Fleet"
$runtime = Join-Path $pkg "runtime"
New-Item -ItemType Directory -Path $work | Out-Null
python macos/tools/stage-workflows.py $pkg
if ($LASTEXITCODE) { throw "Workflow export failed" }
Copy-Item sources/windows_ocr.py "$pkg/sources/"
Copy-Item windows/host.py,windows/README.md $pkg
Invoke-WebRequest -UseBasicParsing https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip -OutFile "$work/python.zip"
if ((Get-FileHash "$work/python.zip").Hash -ne '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3') { throw "CPython checksum mismatch" }
Expand-Archive "$work/python.zip" $runtime
@("python312.zip",".","..","Lib/site-packages","import site") | Set-Content -Encoding ascii "$runtime/python312._pth"
python -m pip install --no-compile --disable-pip-version-check --target "$runtime/Lib/site-packages" -r windows/ocr-requirements.txt 'PyYAML>=6,<7' 'Pillow>=10,<13' pure-python-adb==0.3.0.dev0 'aiofiles>=23,<26' 'Appium-Python-Client>=4,<6'
if ($LASTEXITCODE) { throw "Dependency installation failed" }
& "$runtime/python.exe" -B -c "from sources import starter, host_bridge, windows_ocr; print('Host imports OK')"
if ($LASTEXITCODE) { throw "Packaged imports failed" }
# Exercise the release downloader in a private, empty SDK location outside the archive.
@'
import os, pathlib, subprocess, sys
base = pathlib.Path(sys.argv[1]).resolve()
base.mkdir()
os.chdir(base)
os.environ.update(LOCALAPPDATA=str(base), PATH=str(base))
for key in ('ANDROID_HOME', 'ANDROID_SDK_ROOT'):
    os.environ.pop(key, None)
import host
host.configure()
from sources.platform_tools import ensure_adb, find_adb
if find_adb() is not None:
    raise RuntimeError("The download test must start with an empty SDK")
adb = ensure_adb()
if not adb.resolve().is_relative_to(base) or host.resolve_adb() != adb:
    raise RuntimeError("Managed ADB was not discovered by the Windows host")
subprocess.run([str(adb), 'version'], check=True, timeout=15)
'@ | Set-Content -Encoding ascii "$work/TestDownload.py"
& "$runtime/python.exe" -B "$work/TestDownload.py" "$work/Isolated SDK"
if ($LASTEXITCODE) { throw "Packaged Platform Tools download failed" }
Remove-Item -LiteralPath "$work/Isolated SDK" -Recurse -Force
$csc = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
@'
using System;
class Fixture {
    static int Main(string[] args) {
        if (args.Length == 0 || args[0] != "devices") return 1;
        Console.WriteLine("List of devices attached");
        foreach (string n in new [] {"One", "Two"})
            Console.WriteLine("EXAMPLE"+n+"\tdevice"+(args.Length > 1 ? " model:Example_"+n : ""));
        return 0;
    }
}
'@ | Set-Content -Encoding ascii "$work/Fixture.cs"
New-Item -ItemType Directory "$pkg/platform-tools" | Out-Null
Push-Location -LiteralPath $work
& $csc /nologo /out:adb.exe Fixture.cs
Pop-Location
if ($LASTEXITCODE) { throw "Synthetic device build failed" }
Copy-Item "$work/adb.exe" "$pkg/platform-tools/adb.exe"
& ./windows/build.ps1 -PackageDirectory $pkg
Set-Location (Split-Path $PSScriptRoot)
python windows/test_package.py $pkg
if ($LASTEXITCODE) { throw "Packaged worker tests failed" }
Remove-Item "$pkg/platform-tools/adb.exe"
Remove-Item "$pkg/platform-tools"
& "$runtime/python.exe" -B -c "from sources.windows_ocr import smoke_test; smoke_test()"
if ($LASTEXITCODE) { throw "Windows OCR failed" }
Get-ChildItem $pkg -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
if (Test-Path "$pkg/platform-tools") { throw "Test SDK must not ship" }
if (Get-ChildItem $pkg -Recurse -File -Include adb.exe,AdbWinApi.dll,AdbWinUsbApi.dll,Tests.exe,Capture.exe) {
    throw "SDK or test executable found in the release package"
}
python -m zipfile -c windows/out/PoGO-Fleet-Windows-x64.zip $pkg
if ($LASTEXITCODE) { throw "Archive failed" }
