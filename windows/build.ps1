# Windows ships the .NET Framework C# compiler. No package downloads required.
$ErrorActionPreference = "Stop"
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
if ($smoke.ExitCode) { throw "Window initialization failed" }
Write-Output "Built and tested out\PoGOFleet.exe"
