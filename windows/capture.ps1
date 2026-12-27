# Render a separate fixture build. Never launch the production host or connect to a device.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (!(Test-Path $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
    New-Item -ItemType Directory -Force out | Out-Null
    $source = Get-Content -LiteralPath Fleet.cs -Raw -Encoding UTF8
    $startup = 'Shown += async (s,e) => await Execute(Connect);'
    if (!$source.Contains($startup)) { throw 'Review the window startup code before capturing fixtures.' }
    $source = $source.Replace($startup, '').Replace('sealed class Fleet : Form', 'sealed partial class Fleet : Form')
    Set-Content -LiteralPath out\FixtureWindow.cs -Value $source -Encoding UTF8
    & $csc /nologo /target:exe /main:PoGoFleet.Capture /out:out\Capture.exe /r:System.Net.Http.dll /r:System.Web.Extensions.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll Bridge.cs out\FixtureWindow.cs Capture.cs
    if ($LASTEXITCODE) { throw 'Screenshot compilation failed' }
    & .\out\Capture.exe
    if ($LASTEXITCODE) { throw 'Windows interface capture failed' }
    Get-Item -LiteralPath out\Windows.png
} finally {
    Pop-Location
}
