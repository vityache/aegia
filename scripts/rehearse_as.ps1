# On a throwaway Windows: the same rehearsal for an ordinary person whose name is not in Latin letters.
# Such a name is in every path of hers, and she is no administrator.
param([string]$Seen, [string]$Installer)
$ErrorActionPreference = "Stop"
if ($env:GITHUB_ACTIONS -ne "true") { throw "This one is only for a computer that is thrown away afterwards." }
$name = "Елена Львовна"
$password = ConvertTo-SecureString ("Aa1!" + [guid]::NewGuid().ToString("N")) -AsPlainText -Force
New-LocalUser -Name $name -Password $password | Out-Null
Add-LocalGroupMember -SID "S-1-5-32-545" -Member $name
New-Item -ItemType Directory -Force $Seen | Out-Null
icacls $Seen /grant "*S-1-5-32-545:(OI)(CI)M" | Out-Null
icacls (Get-Location).Path /grant "*S-1-5-32-545:(OI)(CI)RX" | Out-Null
$python = (Get-Command python).Source
$start = Join-Path $Seen "start.cmd"
@"
@echo off
set GITHUB_ACTIONS=true
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1
set PATH=$(Split-Path $python);$(Split-Path $python)\Scripts;%PATH%
echo %USERPROFILE%
cd /d "$((Get-Location).Path)"
"$python" -X utf8 scripts\rehearse_here.py "$Seen\run" "$Installer" > "$Seen\said.txt" 2>&1
exit /b %ERRORLEVEL%
"@ | Set-Content -Encoding ascii $start
$who = New-Object Management.Automation.PSCredential $name, $password
$run = Start-Process cmd.exe -ArgumentList "/c", "`"$start`"" -Credential $who -LoadUserProfile -UseNewEnvironment -WorkingDirectory $Seen -PassThru
$null = $run.Handle
$ended = $run.WaitForExit(900000)
Get-Content -Encoding utf8 "$Seen\said.txt"
if (-not $ended) { throw "Not finished in 15 minutes" }
exit $run.ExitCode
