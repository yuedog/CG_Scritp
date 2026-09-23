[CmdletBinding()]
param([ValidateSet('Install','Uninstall')][string]$Mode='Install', [switch]$ValidateOnly, [switch]$LibraryOnly)
$ErrorActionPreference='Stop'
$script:ProductId='com.mattelink.blenderexr'
$script:ProductName='MatteLink Blender EXR'
$script:PackageRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))

function Assert-OwnedPath([string]$Root,[string]$Path) {
    $base=[IO.Path]::GetFullPath($Root).TrimEnd('\')
    $full=[IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($base+'\',[StringComparison]::OrdinalIgnoreCase)) {throw "Path is outside MatteLink installation: $full"}
    $cursor=$full
    while ($cursor -and $cursor.Length -ge $base.Length) {
        if (Test-Path -LiteralPath $cursor) {
            $entry=Get-Item -LiteralPath $cursor -Force
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {throw "Refusing linked path: $cursor"}
        }
        $cursor=[IO.Path]::GetDirectoryName($cursor)
    }
    return $full
}
function Read-Receipt([string]$Root) {
    $file=Assert-OwnedPath $Root (Join-Path $Root '.mattelink-install.json')
    if (-not (Test-Path -LiteralPath $file)) {return $null}
    $r=Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($r.productId -ne $script:ProductId -or $r.root -ne [IO.Path]::GetFullPath($Root)) {throw '安装记录不匹配，已停止，未删除文件。'}
    return $r
}
function Write-Receipt([string]$Root,$Receipt) {
    $file=Assert-OwnedPath $Root (Join-Path $Root '.mattelink-install.json')
    $Receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $file -Encoding UTF8
}
function Get-Upia {
    $bases=@([Environment]::GetFolderPath('CommonProgramFiles'),${env:CommonProgramFiles(x86)}) | Where-Object {$_}
    foreach($base in $bases) {
        $p=Join-Path $base 'Adobe\Adobe Desktop Common\RemoteComponents\UPI\UnifiedPluginInstallerAgent\UnifiedPluginInstallerAgent.exe'
        if(Test-Path -LiteralPath $p){return $p}
    }
    throw '未找到 Adobe 官方安装器。请先安装或修复 Creative Cloud Desktop，再运行此 BAT。'
}
function Invoke-Upia([string]$Exe,[string[]]$Arguments) {
    foreach($arg in $Arguments){if($arg.Contains('"') -or $arg.Contains("`n") -or $arg.Contains("`r")){throw 'Invalid Adobe installer argument'}}
    $info=New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName=$Exe
    $info.Arguments=($Arguments | ForEach-Object {'"'+$_+'"'}) -join ' '
    $info.UseShellExecute=$false;$info.CreateNoWindow=$true
    $info.RedirectStandardOutput=$true;$info.RedirectStandardError=$true
    $info.StandardOutputEncoding=New-Object System.Text.UTF8Encoding($false)
    $info.StandardErrorEncoding=New-Object System.Text.UTF8Encoding($false)
    $process=New-Object System.Diagnostics.Process;$process.StartInfo=$info
    try {
        $null=$process.Start()
        $stdout=$process.StandardOutput.ReadToEndAsync();$stderr=$process.StandardError.ReadToEndAsync()
        $process.WaitForExit();$text=$stdout.Result+"`n"+$stderr.Result;$code=$process.ExitCode
    } finally {$process.Dispose()}
    if($Arguments[0] -ne '/list' -and $text.Trim()){Write-Host $text.Trim()}
    if($code -ne 0){throw "Adobe 安装器返回错误 $code。$text"}
    return $text
}
function Get-InstalledNames {
    $names=@($script:ProductId,$script:ProductName)
    $bases=@([Environment]::GetFolderPath('ApplicationData'),[Environment]::GetFolderPath('CommonProgramFiles'),${env:CommonProgramFiles(x86)}) | Where-Object {$_}
    foreach($base in $bases){
        $folder=Join-Path $base 'Adobe\UXP\Plugins\External'
        if(-not(Test-Path -LiteralPath $folder)){continue}
        foreach($dir in @(Get-ChildItem -LiteralPath $folder -Directory -Filter ($script:ProductId+'_*'))){
            $file=Join-Path $dir.FullName 'manifest.json'
            if(Test-Path -LiteralPath $file){
                $manifest=Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
                # Identify by the stable ID, never by a fuzzy display-name match.
                if($manifest.id -eq $script:ProductId -and $manifest.name){$names+=[string]$manifest.name}
            }
        }
    }
    return @($names | Select-Object -Unique)
}
function Get-RegisteredName([string]$Exe) {
    $listing=Invoke-Upia $Exe @('/list','all')
    foreach($name in @(Get-InstalledNames)) {
        $pattern='(?m)^\s*\S+\s+('+[regex]::Escape($name)+')\s+\d[\w.\-]*\s*$'
        if($listing -match $pattern){return $Matches[1]}
    }
    return $null
}
function Stop-OwnedHelper([string]$Root) {
    $expected=Assert-OwnedPath $Root (Join-Path $Root 'windows\MatteLink-Helper\MatteLink-Helper.exe')
    Get-CimInstance Win32_Process -Filter "Name='MatteLink-Helper.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
        if($_.ExecutablePath -and [string]::Equals($_.ExecutablePath,$expected,[StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $_.ProcessId -ErrorAction Stop
        }
    }
}
function Remove-OwnedPayload([string]$Root,$Receipt) {
    $preserved=@();$directories=@{}
    # Validate the complete ledger before any delete; never follow a junction or traversal.
    foreach($f in $Receipt.files){$null=Assert-OwnedPath $Root (Join-Path $Root $f.path)}
    foreach($f in $Receipt.files){
        $p=Assert-OwnedPath $Root (Join-Path $Root $f.path)
        if(Test-Path -LiteralPath $p){
            if((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -eq $f.sha256){Remove-Item -LiteralPath $p -Force}
            else{$preserved+=$f.path}
        }
        $dir=[IO.Path]::GetDirectoryName($p)
        while($dir -and $dir.Length -gt $Root.Length){$directories[$dir]=$true;$dir=[IO.Path]::GetDirectoryName($dir)}
    }
    foreach($dir in @($directories.Keys | Sort-Object Length -Descending)){
        if((Test-Path -LiteralPath $dir) -and @(Get-ChildItem -LiteralPath $dir -Force).Count -eq 0){Remove-Item -LiteralPath $dir -Force}
    }
    if($preserved.Count){Write-Host ('已保留修改过的文件：'+($preserved -join ', '));return $false}
    Remove-Item -LiteralPath (Join-Path $Root '.mattelink-install.json') -Force
    if(@(Get-ChildItem -LiteralPath $Root -Force).Count -eq 0){Remove-Item -LiteralPath $Root -Force}
    return $true
}
function Remove-DesktopShortcut([string]$Root,$Receipt) {
    if(-not $Receipt.shortcut){return}
    $allowed=Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'MatteLink.lnk'
    if($Receipt.shortcut -ne $allowed){throw '快捷方式路径不匹配，未删除。'}
    if(Test-Path -LiteralPath $allowed){
        $shell=New-Object -ComObject WScript.Shell
        if($shell.CreateShortcut($allowed).TargetPath -eq (Join-Path $Root 'Start-MatteLink.cmd')){Remove-Item -LiteralPath $allowed -Force}
    }
}
function Clear-LegacyHelper([string]$Root) {
    $receipt=Read-Receipt $Root
    if(-not $receipt){return}
    Stop-OwnedHelper $Root
    Remove-DesktopShortcut $Root $receipt
    $null=Remove-OwnedPayload $Root $receipt
}
function Install-MatteLink([string]$Source,[string]$Root,[string]$Upia) {
    $ccx=Join-Path $Source 'installer\com.mattelink.blenderexr_PS.ccx'
    if(-not(Test-Path -LiteralPath $ccx)){throw '缺少 CCX，请完整解压最新版安装包。'}
    Write-Host '正在安装无需连接的 MatteLink 0.3.9 面板…'
    $null=Invoke-Upia $Upia @('/install',$ccx)
    if(-not(Get-RegisteredName $Upia)){throw '未能验证 Adobe 安装结果，请查看上方错误。'}
    try{Clear-LegacyHelper $Root}catch{Write-Warning ('新版已安装；旧 helper 清理失败：'+$_.Exception.Message)}
    Write-Host '安装完成。重启 Photoshop，在插件菜单打开 MatteLink，直接加载 EXR。无需启动 helper，无需连接码。' -ForegroundColor Green
}
function Uninstall-MatteLink([string]$Root,[string]$Upia) {
    $name=Get-RegisteredName $Upia
    if($name){$null=Invoke-Upia $Upia @('/remove',$name);if(Get-RegisteredName $Upia){throw 'Adobe 仍显示插件已安装，请关闭 Photoshop 后重试。'}}
    Clear-LegacyHelper $Root
    Write-Host '卸载完成。EXR、PSD 和解压安装包均保留。' -ForegroundColor Green
}
if($LibraryOnly){return}
try {
    $root=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\MatteLink'
    $upia=Get-Upia
    if($ValidateOnly){
        Write-Host "Adobe installer: $upia`nLegacy helper directory (cleanup only): $root"
        if($Mode -eq 'Install' -and -not(Test-Path -LiteralPath (Join-Path $script:PackageRoot 'installer\com.mattelink.blenderexr_PS.ccx'))){throw 'CCX missing'}
        Write-Host '检查通过；未安装或删除任何内容。';exit 0
    }
    if($Mode -eq 'Install'){Install-MatteLink $script:PackageRoot $root $upia}
    else{Uninstall-MatteLink $root $upia}
    exit 0
} catch {
    Write-Host ("`n操作未完成："+$_.Exception.Message) -ForegroundColor Red
    Write-Host '请保留本窗口错误信息，关闭 Photoshop 后重试；如 Adobe 明确提示权限不足，再以管理员身份运行。'
    exit 1
}
