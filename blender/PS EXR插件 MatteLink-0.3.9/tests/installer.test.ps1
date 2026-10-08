param([string]$TestRoot)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '..\scripts\Setup.ps1') -LibraryOnly
if(-not $TestRoot -or (Test-Path -LiteralPath $TestRoot)){throw 'Pass a new disposable test directory'}
$base=[IO.Path]::GetFullPath($TestRoot);New-Item -ItemType Directory -Path (Join-Path $base 'source\installer') -Force | Out-Null
Set-Content -LiteralPath (Join-Path $base 'source\installer\com.mattelink.blenderexr_PS.ccx') -Value 'fixture'
$script:registered=$null;$script:fail=$false
function Invoke-Upia([string]$Exe,[string[]]$Arguments){if($script:fail){throw 'Injected Adobe error'};if($Arguments[0] -eq '/install'){$script:registered=$script:ProductName};if($Arguments[0] -eq '/remove'){$script:registered=$null};return ''}
function Get-RegisteredName([string]$Exe){return $script:registered}
function Stop-OwnedHelper([string]$Root){}
function Remove-DesktopShortcut([string]$Root,$Receipt){}
$root=Join-Path $base 'legacy'
Install-MatteLink (Join-Path $base 'source') $root 'mock'
if(-not $script:registered -or (Test-Path -LiteralPath $root)){throw 'Native install created helper or did not register'}
New-Item -ItemType Directory -Path $root | Out-Null
Set-Content -LiteralPath (Join-Path $root 'owned.dll') -Value 'fixture'
Set-Content -LiteralPath (Join-Path $root 'my.exr') -Value 'USER FILE'
$r=@{productId=$script:ProductId;root=$root;files=@(@{path='owned.dll';sha256=(Get-FileHash -LiteralPath (Join-Path $root 'owned.dll')).Hash});shortcut=$null}
Write-Receipt $root $r
Install-MatteLink (Join-Path $base 'source') $root 'mock'
if((Test-Path -LiteralPath (Join-Path $root 'owned.dll')) -or -not(Test-Path -LiteralPath (Join-Path $root 'my.exr'))){throw 'Legacy cleanup failed'}
Uninstall-MatteLink $root 'mock';if($script:registered){throw 'Uninstall failed'}
$script:fail=$true;$blocked=$false;try{Install-MatteLink (Join-Path $base 'source') $root 'mock'}catch{$blocked=$true};if(-not $blocked){throw 'Ignored Adobe failure'}
Write-Host 'PASS native installer: no helper install, legacy cleanup preserves user data, uninstall, Adobe failure'
