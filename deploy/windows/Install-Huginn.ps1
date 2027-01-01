#Requires -Version 5.1
#Requires -PSEdition Desktop
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$UserName,
    [string]$DataDir = "$env:ProgramData\Huginn\Data",
    [string]$BackupDir = "$env:ProgramData\Huginn\Backups",
    [switch]$Initialize,
    [ValidateNotNullOrEmpty()][string]$McpPublicUrl
)
$ErrorActionPreference = 'Stop'

# Task Scheduler expands percent variables. Use absolute local, non-nested paths.
function Get-LocalFolder([string]$Path) {
    if ($Path -notmatch '^[a-z]:\\' -or $Path -match '[%"]') {
        throw "Use an absolute local path without percent signs: $Path"
    }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if ($full.Length -lt 4 -or [IO.DriveInfo]::new($full.Substring(0, 3)).DriveType -ne 'Fixed') {
        throw "A folder on a fixed local disk is required: $Path"
    }
    for ($dir = [IO.DirectoryInfo]::new($full); $dir; $dir = $dir.Parent) {
        if ($dir.Exists -and ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Use a path without links or junctions: $Path"
        }
    }
    return $full
}

function New-PrivateFolder([string]$Path) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($id in @('S-1-5-18', 'S-1-5-32-544', $account.SID.Value)) {
        $rights = if ($id -eq $account.SID.Value) { 'Modify' } else { 'FullControl' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($id), $rights, 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
    }
    [void][IO.Directory]::CreateDirectory($Path, $acl)
}

$app = Get-LocalFolder (Join-Path $PSScriptRoot '..\..')
$DataDir = Get-LocalFolder $DataDir
$paths = @($app, $DataDir)
if ($McpPublicUrl) {
    if ($Initialize) { throw 'Register MCP separately, without -Initialize.' }
    # Only an HTTPS DNS name on the standard port and an exact, case-sensitive path.
    if ($McpPublicUrl -cnotmatch '\Ahttps://(?=.{1,253}/mcp\z)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}/mcp\z') {
        throw 'Expected https://your.domain/mcp without credentials, port, query or fragment.'
    }
} else {
    $BackupDir = Get-LocalFolder $BackupDir
    $paths += $BackupDir
}
foreach ($path in $paths) {
    $nested = @($paths | Where-Object { "$_\".StartsWith("$path\", [StringComparison]::OrdinalIgnoreCase) })
    if ($nested.Count -ne 1) { throw 'Use separate application, data and backup directories.' }
}

$python = Join-Path $app '.venv\Scripts\python.exe'
$manage = Join-Path $app 'manage.py'
$backup = Join-Path $app 'backup.py'
$template = Join-Path $app 'sources.json'
$config = Join-Path $DataDir 'sources.json'
$outputDir = Join-Path $DataDir 'out'
if ($Initialize -and ((Test-Path -LiteralPath $DataDir) -or (Test-Path -LiteralPath $BackupDir))) {
    throw 'Initialization requires new data and backup directories. To reuse existing data omit -Initialize.'
}
if ($McpPublicUrl) {
    $names = @('Huginn-MCP')
    $ai = Join-Path $app 'ai.py'
    $database = Join-Path $outputDir 'monitor\state.sqlite3'
    $required = @($python, $ai, $database, "$database.mcp-keys.sqlite3")
} else {
    $names = @('Huginn', 'Huginn-Backup')
    $inputConfig = if ($Initialize) { $template } else { $config }
    $required = @($python, $manage, $backup, $inputConfig)
}
foreach ($file in $required) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf) -or
            ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Missing file or link: $file"
    }
}

# Local, enabled ordinary user only. Exclude built-in accounts and administrators.
$account = Get-LocalUser -Name $UserName
if ($account.Name -ne $UserName -or -not $account.Enabled -or
        $account.SID.Value -notmatch '^S-1-5-21-\d+-\d+-\d+-[1-9]\d{3,}$' -or
        (Get-LocalGroupMember -SID 'S-1-5-32-544' | Where-Object { $_.SID -eq $account.SID })) {
    throw 'Supply the exact name of a dedicated non-administrator local user.'
}
$identity = "$env:COMPUTERNAME\$UserName"
$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$root = $scheduler.GetFolder('\')
foreach ($existing in $root.GetTasks(1)) {
    if ($existing.Name -in $names) { throw "Task already exists: $($existing.Name)" }
}

function New-HuginnDefinition([string]$Name, [string]$Arguments) {
    $task = $scheduler.NewTask(0)
    $task.RegistrationInfo.Description = "Huginn Python v1 / $Name"
    $task.Principal.UserId = $identity
    $task.Principal.LogonType = 1  # TASK_LOGON_PASSWORD, runs while logged off
    $task.Principal.RunLevel = 0   # TASK_RUNLEVEL_LUA
    $task.Settings.Enabled = $false
    $task.Settings.MultipleInstances = 2  # TASK_INSTANCES_IGNORE_NEW
    $task.Settings.DisallowStartIfOnBatteries = $false
    $task.Settings.StopIfGoingOnBatteries = $false
    $task.Settings.StartWhenAvailable = $true
    $action = $task.Actions.Create(0)
    $action.Path = $python
    $action.WorkingDirectory = $app
    $action.Arguments = $Arguments
    return $task
}

if ($McpPublicUrl) {
    $mcpArgs = '-B -X utf8 "{0}" http --database "{1}" --public-url "{2}" --port 8766' -f $ai, $database, $McpPublicUrl
    $main = New-HuginnDefinition $names[0] $mcpArgs
} else {
    $mainArgs = '-B -X utf8 "{0}" --service --config "{1}" --out "{2}"' -f $manage, $config, $outputDir
    $main = New-HuginnDefinition $names[0] $mainArgs
}
$main.Settings.ExecutionTimeLimit = 'PT0S'
$main.Settings.RestartInterval = 'PT1M'
$main.Settings.RestartCount = 5
$boot = $main.Triggers.Create(8)  # TASK_TRIGGER_BOOT
$boot.Delay = if ($McpPublicUrl) { 'PT1M' } else { 'PT30S' }

$definitions = @($main)
if (-not $McpPublicUrl) {
    $copyArgs = '-B -X utf8 "{0}" create --config "{1}" --out "{2}" --dest "{3}" --keep 14' -f $backup, $config, $outputDir, $BackupDir
    $copy = New-HuginnDefinition $names[1] $copyArgs
    $copy.Settings.ExecutionTimeLimit = 'PT2H'
    $daily = $copy.Triggers.Create(2)  # TASK_TRIGGER_DAILY
    $daily.DaysInterval = 1
    $next = [DateTime]::Today.AddMinutes(150)
    if ($next -le [DateTime]::Now) { $next = $next.AddDays(1) }
    $daily.StartBoundary = $next.ToString("yyyy-MM-dd'T'HH:mm:ss", [Globalization.CultureInfo]::InvariantCulture)
    $definitions += $copy
}

$secret = Read-Host "Windows password for $identity" -AsSecureString
$registered = @()
try {
    $credential = [PSCredential]::new($identity, $secret)
    for ($i = 0; $i -lt $names.Count; $i++) {
        # TASK_CREATE only. Pass the password straight to the local scheduler API.
        $registered += $root.RegisterTaskDefinition($names[$i], $definitions[$i], 2, $identity,
            $credential.GetNetworkCredential().Password, 1, $null)
    }
    if ($Initialize) {
        New-PrivateFolder $DataDir
        [IO.File]::Copy($template, $config, $false)
    }
    if (-not $McpPublicUrl -and -not (Test-Path -LiteralPath $BackupDir -PathType Container)) { New-PrivateFolder $BackupDir }
    foreach ($task in $registered) { $task.Enabled = $true }
} catch {
    foreach ($task in $registered) { $root.DeleteTask($task.Name, 0) }
    throw
} finally {
    $secret.Dispose()
}
Write-Host "Registered. After preflight, run: Start-ScheduledTask -TaskName $($names[0])"
