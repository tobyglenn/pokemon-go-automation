# Windows ships the .NET Framework C# compiler. No package downloads required.
param([string]$PackageDirectory)
$ErrorActionPreference = "Stop"
if ($PackageDirectory) { $PackageDirectory = (Resolve-Path -LiteralPath $PackageDirectory).Path }
Set-Location $PSScriptRoot
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (!(Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
New-Item -ItemType Directory -Force out | Out-Null
$common = @('/nologo', '/optimize+', '/platform:anycpu', '/r:System.Net.Http.dll', '/r:System.Web.Extensions.dll')
& $csc @common /target:exe /out:out\Tests.exe Bridge.cs Tests.cs
if ($LASTEXITCODE) { throw "Test compilation failed" }
& .\out\Tests.exe
if ($LASTEXITCODE) { throw "Bridge tests failed" }
& $csc @common /r:System.Drawing.dll /r:System.Windows.Forms.dll /target:winexe /out:out\PoGOFleet.exe Bridge.cs Fleet.cs
if ($LASTEXITCODE) { throw "Windows build failed" }
$smoke = Start-Process -FilePath "$PSScriptRoot\out\PoGOFleet.exe" -ArgumentList '--self-test' -PassThru -Wait
if (!$smoke.WaitForExit(30000)) { $smoke.Kill(); throw "Window startup timed out" }
if ($smoke.ExitCode) { throw "Window initialization failed" }
Write-Output "Built and tested out\PoGOFleet.exe"

# The runtime and host must already be staged by the package builder.
if ($PackageDirectory) {
    $target = Join-Path $PackageDirectory 'PoGOFleet.exe'
    Copy-Item -LiteralPath "$PSScriptRoot\out\PoGOFleet.exe" -Destination $target -Force
    $test = Start-Process -FilePath $target -WorkingDirectory $PSScriptRoot -ArgumentList '--host-test' -PassThru -Wait
    if (!$test.WaitForExit(60000)) { $test.Kill(); throw "Host startup timed out" }
    if ($test.ExitCode) { throw "Local Android host test failed ($($test.ExitCode))" }
    Write-Output "Verified local startup, authenticated status and shutdown"
}
