# Install LibreFirma on Windows 10 or 11, for the current user (no administrator needed):
#
#   irm @BASE@/install.ps1 | iex
#
# Downloads the latest installer from this project's GitHub releases and runs
# it silently. Run it again to update.
# To remove LibreFirma: Settings > Apps > Installed apps > LibreFirma > Uninstall.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest is much faster without it
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$url = 'https://github.com/@REPO@/releases/latest/download/LibreFirma-setup.exe'
$setup = Join-Path ([IO.Path]::GetTempPath()) 'LibreFirma-setup.exe'

Write-Host 'Downloading LibreFirma...'
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $setup
if ((Get-Item $setup).Length -lt 5MB) { throw 'The download is incomplete. Try again.' }

Write-Host 'Installing...'
$p = Start-Process -FilePath $setup -ArgumentList '/SILENT', '/SUPPRESSMSGBOXES', '/CURRENTUSER', '/NORESTART' -Wait -PassThru
Remove-Item $setup -ErrorAction SilentlyContinue
if ($p.ExitCode -ne 0) { throw "The installer failed (code $($p.ExitCode))." }

Write-Host 'LibreFirma is installed. Find it in the Start menu.'
$exe = Join-Path $env:LOCALAPPDATA 'Programs\LibreFirma\bin\LibreFirma.exe'
if (Test-Path $exe) { Start-Process $exe }
