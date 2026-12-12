#requires -Version 5.1
[CmdletBinding()]
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$appSource = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$bundle = Split-Path $appSource -Parent
$seed = Join-Path $bundle 'data'
$app = Join-Path $env:ProgramFiles 'ArcEvent'
$state = Join-Path $env:ProgramData 'ArcEvent'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$description = 'ArcEvent Windows native deployment'
$label = '.arc-windows-release'
$taskPrefix = 'ArcEvent-'
$verifiedFiles = New-Object 'System.Collections.Generic.List[string]'

function Test-Bundle {
    $manifest = Join-Path $bundle 'SHA256SUMS.txt'
    $count = 0
    foreach ($line in [IO.File]::ReadLines($manifest)) {
        if ($line -notmatch '^([a-f0-9]{64})  ((ArcServer|data)/.+)$') { throw 'Invalid bundle manifest' }
        $expected = $Matches[1]
        $relative = $Matches[2]
        $target = [IO.Path]::GetFullPath((Join-Path $bundle $relative))
        if (-not $target.StartsWith($bundle + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid manifest path' }
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $expected) { throw "File checksum mismatch: $relative" }
        [void]$verifiedFiles.Add($relative)
        $count++
    }
    if ($count -lt 20 -or -not (Test-Path -LiteralPath (Join-Path $seed 'paper\ledger.sqlite'))) { throw 'Incomplete release' }
    Write-Host "Verified $count package files."
}

function Protect-State([string]$path) {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($entry in @(@($admins,'FullControl'), @((New-Object Security.Principal.SecurityIdentifier('S-1-5-18')),'FullControl'), @((New-Object Security.Principal.SecurityIdentifier('S-1-5-19')),'Modify'))) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($entry[0],$entry[1],'ContainerInherit,ObjectInherit','None','Allow')))
    }
    Set-Acl -LiteralPath $path -AclObject $acl
}

function Install-Directory([string]$source, [string]$destination, [bool]$private) {
    $marker = Join-Path $destination $label
    if (Test-Path -LiteralPath $destination) {
        $dir = Get-Item -LiteralPath $destination
        if ($dir.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint) -or -not (Test-Path -LiteralPath $marker -PathType Leaf)) {
            throw "Existing directory does not belong to this installer: $destination"
        }
        if (-not $private -and [IO.File]::ReadAllText($marker) -ne $releaseId) { throw "Different release already installed under $destination" }
        return
    }
    $parent = (Resolve-Path -LiteralPath (Split-Path $destination -Parent)).Path
    $stage = Join-Path $parent ('ArcEvent-install-' + [Guid]::NewGuid().ToString('N'))
    [void](New-Item -ItemType Directory -Path $stage)
    if ($private) { Protect-State $stage }
    $prefix = (Split-Path $source -Leaf) + '/'
    foreach ($relative in $verifiedFiles) {
        if (-not $relative.StartsWith($prefix, [StringComparison]::Ordinal)) { continue }
        $target = Join-Path $stage $relative.Substring($prefix.Length)
        [void][IO.Directory]::CreateDirectory((Split-Path $target -Parent))
        Copy-Item -LiteralPath (Join-Path $bundle $relative) -Destination $target
    }
    [IO.File]::WriteAllText((Join-Path $stage $label), $releaseId)
    if ((Split-Path (Resolve-Path -LiteralPath $stage).Path -Parent) -ne $parent -or (Split-Path $destination -Parent) -ne $parent) { throw 'Unexpected install location' }
    [IO.Directory]::Move($stage, $destination)
}

function New-RecurringTrigger([int]$minutes, [int]$second) {
    $next = (Get-Date).Date.AddMinutes([math]::Ceiling(((Get-Date).TimeOfDay.TotalMinutes) / $minutes) * $minutes).AddSeconds($second)
    return New-ScheduledTaskTrigger -Once -At $next -RepetitionInterval (New-TimeSpan -Minutes $minutes)
}

function Set-ArcTask([string]$name, [string]$exe, [string]$arguments, $trigger, [bool]$forever) {
    $task = $taskPrefix + $name
    $existing = Get-ScheduledTask -TaskName $task -TaskPath '\' -ErrorAction SilentlyContinue
    if ($existing -and $existing.Description -ne $description) { throw "Task already exists: $task" }
    $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $app
    $options = @{MultipleInstances='IgnoreNew'; StartWhenAvailable=$true; ExecutionTimeLimit=(New-TimeSpan -Minutes 15)}
    if ($forever) {
        $options.ExecutionTimeLimit = [TimeSpan]::Zero
        $options.RestartCount = 999
        $options.RestartInterval = New-TimeSpan -Minutes 1
    }
    $settings = New-ScheduledTaskSettingsSet @options
    Register-ScheduledTask -TaskName $task -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $description -Force | Out-Null
}

Test-Bundle
if ($CheckOnly) { return }
if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) { throw 'Use 64-bit PowerShell on Windows Server x64.' }
if (-not (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Start PowerShell as Administrator.' }
$mutex = New-Object Threading.Mutex($false,'Global\ArcEvent.Install')
if (-not $mutex.WaitOne(0)) { throw 'Another installation is in progress' }
try {
    $releaseId = (Get-FileHash -LiteralPath (Join-Path $bundle 'SHA256SUMS.txt')).Hash
    $first = -not (Test-Path -LiteralPath (Join-Path $app $label))
    if ($first) {
        $occupied = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in @(80,443,18746,18747) })
        if ($occupied.Count) { throw ('A required port is already in use: ' + (($occupied.LocalPort | Sort-Object -Unique) -join ', ')) }
    }
    Install-Directory $appSource $app $false
    Install-Directory $seed $state $true
    $python = Join-Path $app 'runtime\python.exe'
    $caddy = Join-Path $app 'gateway\caddy.exe'
    $ledger = Join-Path $state 'paper\ledger.sqlite'
    $passwordSet = Join-Path $state '.admin-password-initialized'
    if (-not (Test-Path -LiteralPath $passwordSet)) {
        & $python -B (Join-Path $app 'windows\set_admin_password.py') $ledger
        if ($LASTEXITCODE -ne 0) { throw 'Admin password was not initialized' }
        [IO.File]::WriteAllText($passwordSet,'1')
    }
    foreach ($folder in @('logs','tls')) { [void](New-Item -ItemType Directory -Path (Join-Path $state $folder) -Force) }
    $config = Join-Path $app 'gateway\Caddyfile'
    $template = [IO.File]::ReadAllText((Join-Path $app 'windows\Caddyfile'))
    [IO.File]::WriteAllText($config,$template.Replace('@@STATE@@',$state.Replace('\','/')), (New-Object Text.UTF8Encoding($false)))
    & $caddy validate --config $config --adapter caddyfile
    if ($LASTEXITCODE -ne 0) { throw 'Caddy configuration check failed' }
    $serviceUser = (New-Object Security.Principal.SecurityIdentifier('S-1-5-19')).Translate([Security.Principal.NTAccount]).Value
    $principal = New-ScheduledTaskPrincipal -UserId $serviceUser -LogonType ServiceAccount -RunLevel Limited
    $onBoot = New-ScheduledTaskTrigger -AtStartup
    $entry = Join-Path $app 'windows\task_entry.py'
    $tasks = @('paper','admin','ios','binance-history','consensus','index-history')
    foreach ($job in $tasks) {
        $trigger = $onBoot
        if ($job -eq 'consensus') { $trigger = New-RecurringTrigger 1 3 }
        if ($job -eq 'index-history') { $trigger = New-RecurringTrigger 5 20 }
        Set-ArcTask $job $python ('-B "' + $entry + '" ' + $job + ' "' + $state + '"') $trigger ($job -notin @('consensus','index-history'))
    }
    Set-ArcTask 'HTTPS' $caddy ('run --config "' + $config + '" --adapter caddyfile') $onBoot $true
    foreach ($name in @('paper','admin','ios','binance-history')) {
        if ((Get-ScheduledTask -TaskName ($taskPrefix + $name)).State -ne 'Running') { Start-ScheduledTask -TaskName ($taskPrefix + $name) }
    }
    $webReady = $false
    for ($i=0; $i -lt 30; $i++) {
        try {
            $webReady = (Invoke-WebRequest http://127.0.0.1:18747/admin/ -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200
            $api = Invoke-RestMethod http://127.0.0.1:18746/api/health -TimeoutSec 2
            $webReady = $webReady -and $api.ok -and $api.service -eq 'arc-paper' -and $api.mode -eq 'paper'
            if ($webReady) { break }
        } catch { $webReady = $false }
        Start-Sleep -Seconds 1
    }
    if (-not $webReady) { throw "Loopback readiness failed. Inspect $state\logs before enabling HTTPS." }
    $ruleName = 'ArcEvent-Native-Gateway'
    if (-not (Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -Name $ruleName -DisplayName 'ArcEvent HTTPS and certificate validation' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 80,443 -Program $caddy -Profile Any | Out-Null
    } else {
        $filter = Get-NetFirewallRule -Name $ruleName | Get-NetFirewallApplicationFilter
        if ($filter.Program -ne $caddy) { throw "Existing firewall rule belongs to a different program: $ruleName" }
        Set-NetFirewallRule -Name $ruleName -Enabled True -Direction Inbound -Action Allow -Protocol TCP -LocalPort 80,443 -Program $caddy -Profile Any | Out-Null
    }
    if ((Get-ScheduledTask -TaskName ($taskPrefix + 'HTTPS')).State -ne 'Running') { Start-ScheduledTask -TaskName ($taskPrefix + 'HTTPS') }
    $gatewayReady = $false
    for ($i=0; $i -lt 25; $i++) {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 443 -ErrorAction SilentlyContinue)
        foreach ($listener in $listeners) {
            $process = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $listener.OwningProcess) -ErrorAction SilentlyContinue
            if ($process.ExecutablePath -eq $caddy) { $gatewayReady = $true; break }
        }
        if ($gatewayReady) { break }
        Start-Sleep -Seconds 1
    }
    if (-not $gatewayReady) { throw "Gateway did not bind TCP 443. Inspect $state\logs\gateway.log and the ArcEvent-HTTPS task." }
    Write-Host 'Local services ready. Open https://paper.example.com/admin/ after the gateway issues its certificate.'
    Write-Host "Logs: $state\logs"
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
