@echo off
setlocal
set "YUEDOG_BAT=%~f0"
set "YUEDOG_ACTION=%~1"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$s=[IO.File]::ReadAllText($env:YUEDOG_BAT); & ([scriptblock]::Create($s.Substring($s.LastIndexOf('# POWERSHELL_PAYLOAD')+20)))"
set "YUEDOG_RC=%errorlevel%"
if "%~1"=="" pause
exit /b %YUEDOG_RC%
# POWERSHELL_PAYLOAD
$ErrorActionPreference = 'Stop'
$plugin = 'G:\nuke\Yuedog_Tools'
$begin = '# >>> YUEDOG_TOOLS MANAGED BLOCK >>>'
$end = '# <<< YUEDOG_TOOLS MANAGED BLOCK <<<'
$enc = [Text.Encoding]::GetEncoding(28591)
try {
    if (-not $env:USERPROFILE) { throw 'USERPROFILE is not set.' }
    $dir = Join-Path $env:USERPROFILE '.nuke'
    $file = Join-Path $dir 'init.py'
    $action = $env:YUEDOG_ACTION
    if (-not $action) {
        Write-Host "`nYuedog Tools - Nuke path manager"
        Write-Host "Plugin: $plugin"
        Write-Host "Config: $file"
        Write-Host "`n1. Install`n2. Uninstall`n3. Check status`n0. Exit"
        $action = Read-Host 'Select'
    }
    switch ($action.ToLowerInvariant()) {
        '1' { $action = 'install' }
        '2' { $action = 'uninstall' }
        '3' { $action = 'status' }
        '0' { exit 0 }
        'install' {}
        'uninstall' {}
        'status' {}
        default { throw 'Use install, uninstall, or status.' }
    }
    $exists = [IO.File]::Exists($file)
    $text = ''
    if ($exists) {
        $bytes = [IO.File]::ReadAllBytes($file)
        if ($bytes -contains 0) { throw 'UTF-16/UTF-32 or binary init.py is unsupported. No changes made.' }
        $text = $enc.GetString($bytes)
    }
    $bom = ''
    if ($text.StartsWith($enc.GetString([byte[]](239,187,191)))) {
        $bom = $text.Substring(0,3)
        $text = $text.Substring(3)
    }
    $b = [regex]::Matches($text, '(?m)^' + [regex]::Escape($begin) + '\r?$')
    $e = [regex]::Matches($text, '(?m)^' + [regex]::Escape($end) + '\r?$')
    $pattern = '(?m)^' + [regex]::Escape($begin) + '\r?\n[\s\S]*?^' + [regex]::Escape($end) + '(?:\r?\n|$)'
    $blocks = [regex]::Matches($text, $pattern)
    if ($b.Count -ne $e.Count -or $b.Count -gt 1 -or $blocks.Count -ne $b.Count -or
        (($text.Contains($begin) -or $text.Contains($end)) -and $blocks.Count -eq 0)) {
        throw 'Managed markers are incomplete or duplicated. No changes made.'
    }
    $installed = $blocks.Count -eq 1
    if ($action -eq 'status') {
        Write-Host "Config: $file"
        Write-Host "init.py exists: $exists"
        Write-Host "Managed block present: $installed"
        Write-Host ('Plugin folder exists: ' + [IO.Directory]::Exists($plugin))
        Write-Host ('menu.py exists: ' + [IO.File]::Exists((Join-Path $plugin 'menu.py')))
        Write-Host 'Configuration check only. Restart Nuke to load changes.'
        exit 0
    }
    if ($action -eq 'install' -and $installed) {
        Write-Host 'Already installed. No changes made.'
        exit 0
    }
    if ($action -eq 'uninstall' -and -not $installed) {
        Write-Host 'No managed block found. No changes made.'
        exit 0
    }
    if ($action -eq 'install') {
        $nl = "`r`n"
        if ($text.Contains("`n") -and -not $text.Contains("`r`n")) { $nl = "`n" }
        $separator = ''
        if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) { $separator = $nl }
        $result = $bom + $text + $separator + $begin + $nl +
            'import nuke' + $nl + 'nuke.pluginAddPath(r"G:\nuke\Yuedog_Tools")' + $nl + $end + $nl
        if (-not [IO.Directory]::Exists($plugin)) { Write-Host "NOTE: Plugin folder is unavailable: $plugin" }
    } else {
        $result = $bom + $text.Remove($blocks[0].Index, $blocks[0].Length)
    }
    [IO.Directory]::CreateDirectory($dir) | Out-Null
    $temp = Join-Path $dir ('init.py.yuedog-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllBytes($temp, $enc.GetBytes($result))
        if ($exists) {
            $current = [IO.File]::ReadAllBytes($file)
            if ([Convert]::ToBase64String($current) -ne [Convert]::ToBase64String($bytes)) {
                throw 'init.py changed during this operation. Please retry.'
            }
            $backup = $file + '.yuedog-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N') + '.bak'
            [IO.File]::Replace($temp, $file, $backup)
            Write-Host "Backup: $backup"
        } else { [IO.File]::Move($temp, $file) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
    Write-Host "$action completed. Restart Nuke."
    exit 0
} catch {
    Write-Host ('ERROR: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}