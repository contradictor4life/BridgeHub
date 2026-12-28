# Creates BridgeHub.lnk (on the Desktop unless -OutDir is given).
param([string]$OutDir = [Environment]::GetFolderPath('Desktop'))
$ErrorActionPreference = 'Stop'

$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "Missing $pythonw - create the venv first (see README.md)." }

$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $OutDir 'BridgeHub.lnk'))
$link.TargetPath = $pythonw
$link.Arguments = '"' + (Join-Path $PSScriptRoot 'launch_bridgehub.pyw') + '"'
$link.WorkingDirectory = $PSScriptRoot
$link.IconLocation = (Join-Path $PSScriptRoot 'static\icon.ico') + ',0'
$link.Description = 'BridgeHub local YouTube briefs'
$link.Save()
Write-Output "Created $($link.FullName)"
