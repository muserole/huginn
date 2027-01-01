#Requires -Version 5.1
#Requires -PSEdition Desktop
#Requires -RunAsAdministrator
[CmdletBinding()]
param([switch]$McpOnly)
$ErrorActionPreference = 'Stop'

$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$root = $scheduler.GetFolder('\')
$targets = @()
$names = @('Huginn', 'Huginn-Backup')
if ($McpOnly) { $names = @('Huginn-MCP') }
foreach ($task in $root.GetTasks(1)) {
    if ($task.Name -notin $names) { continue }
    if ($task.Definition.RegistrationInfo.Description -ne "Huginn Python v1 / $($task.Name)") {
        throw "Unrecognized task, refusing removal: $($task.Name)"
    }
    if ($task.Enabled -or $task.GetInstances(0).Count -gt 0) {
        throw "Disable the selected tasks and wait for all instances to stop before removal: $($task.Name)"
    }
    $targets += $task.Name
}
foreach ($name in $targets) { $root.DeleteTask($name, 0) }
Write-Host 'Huginn task removal complete. All files and accounts were retained.'
