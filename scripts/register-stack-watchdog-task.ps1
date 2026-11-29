#Requires -Version 5.1
<#
.SYNOPSIS
  注册/卸载宿主级栈看门狗（incident 055 拍板实施，2026-11-29）。
.DESCRIPTION
  用户登录时 + 每 5 分钟经无窗口 helper 调起 stack_watchdog.py：
  探活 /api/health，连续失败按「引擎不在→拉 Docker Desktop（卡启动达阈值→
  force-kill 再拉）；引擎在→compose up -d→（冷却后仍失败）restart backend」
  分级自愈。

  脚本本体在注册时**拷贝到 %LOCALAPPDATA%\FinanceAgent\watchdog\**——看门狗必须
  在主检出切分支/脏树上也能跑（2026-11-29 主检出被并行会话切到 closeout/* 分支时
  暴露）；仓库根经 --repo-root 显式指向 -RepoRoot 参数（默认本脚本所在仓库根）。
  重新注册即刷新拷贝（更新脚本后重跑本脚本生效）。

  Python 解析 MUST 用仓库外解释器并做 docker 探针门禁（见正文注释）。
  幂等：重复执行更新同名任务；-Unregister 卸载。维护静默：创建
  <RepoRoot>/tmp/stack_watchdog.maintenance 即停动作。
  动作使用无窗口 helper（GUI 子系统 + CreateNoWindow）——不要改回
  `powershell.exe -WindowStyle Hidden`（Windows 11 默认终端下会弹出可见控制台，
  FinanceAgentLauncher.cs 同款教训）。
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/register-stack-watchdog-task.ps1
  powershell -ExecutionPolicy Bypass -File scripts/register-stack-watchdog-task.ps1 -RepoRoot D:\WorkSpace\finance_analysis_agent
  powershell -ExecutionPolicy Bypass -File scripts/register-stack-watchdog-task.ps1 -Unregister
#>
param(
  [switch]$Unregister,
  [string]$TaskName = 'investment-research-agents-stack-watchdog',
  [int]$IntervalMinutes = 5,
  [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'

if ($Unregister) {
  if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "unregistered: $TaskName"
  } else {
    Write-Output "not found: $TaskName"
  }
  exit 0
}

# Python 解析：MUST 用仓库外 python——仓内 venv python 的子进程继承受限 token
# （#564 家族），docker CLI 连 npipe 报 permission denied → 引擎探活恒 False。
# 候选逐个做 docker 探针门禁，第一个通过的胜出；全失败则 throw（宁可不注册，
# 不注册一个永远探不到引擎的看门狗）。
$dockerExe = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
if (-not (Test-Path $dockerExe)) { $dockerExe = 'docker' }
$candidates = @()
$cmd = Get-Command python -ErrorAction SilentlyContinue
if ($cmd) { $candidates += $cmd.Source }
$py312 = 'D:\Program Files\Python 3.12\python.exe'
if ((Test-Path $py312) -and ($candidates -notcontains $py312)) { $candidates += $py312 }
$candidates += (Join-Path $RepoRoot '.venv\Scripts\python.exe')

$pythonExe = $null
foreach ($candidate in $candidates) {
  if (-not (Test-Path $candidate)) { continue }
  & $candidate -c "import subprocess,sys; sys.exit(subprocess.run([r'$dockerExe','info','--format','{{.ServerVersion}}'],capture_output=True,timeout=60).returncode)"
  if ($LASTEXITCODE -eq 0) {
    $pythonExe = $candidate
    Write-Output "python OK（docker 探针通过）: $candidate"
    break
  }
  Write-Output "python 探针失败（受限 token / 无 docker）: $candidate"
}
if (-not $pythonExe) { throw '没有可用的 python：所有候选的 docker 探针都失败' }
Write-Output "repo-root: $RepoRoot"

# 脚本拷贝到 LOCALAPPDATA 稳定位置：看门狗不随主检出切分支/脏树漂移
# （2026-11-29 主检出被并行会话切到 closeout/* 分支时暴露）；重新注册即刷新拷贝
$sourceScript = Join-Path $PSScriptRoot 'stack_watchdog.py'
if (-not (Test-Path $sourceScript)) { throw "watchdog script not found: $sourceScript" }
$stableDir = Join-Path $env:LOCALAPPDATA 'FinanceAgent\watchdog'
New-Item -ItemType Directory -Force -Path $stableDir | Out-Null
$stableScript = Join-Path $stableDir 'stack_watchdog.py'
Copy-Item -Force $sourceScript $stableScript
Write-Output "script copy: $stableScript"
$taskLog = Join-Path $RepoRoot 'data\stack_watchdog\watchdog-task.log'

# 无窗口 helper：GUI 子系统进程，CreateNoWindow 调 python，不产生可见控制台
$helperDir = Join-Path $env:LOCALAPPDATA 'FinanceAgent\launcher'
$helperSource = Join-Path $PSScriptRoot 'FinanceAgentStackWatchdog.cs'
$helperExe = Join-Path $helperDir 'FinanceAgentStackWatchdog.exe'

function Initialize-HelperExe {
  if (-not (Test-Path $helperSource)) { throw "helper source not found: $helperSource" }
  $needsBuild = (-not (Test-Path $helperExe)) -or
    ((Get-Item $helperExe).LastWriteTimeUtc -lt (Get-Item $helperSource).LastWriteTimeUtc)
  if (-not $needsBuild) { return }

  $csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
  if (-not (Test-Path $csc)) { throw "csc.exe not found: $csc" }

  New-Item -ItemType Directory -Force -Path $helperDir | Out-Null
  $tmpExe = Join-Path $helperDir 'FinanceAgentStackWatchdog.tmp.exe'
  Remove-Item $tmpExe -ErrorAction SilentlyContinue
  & $csc /nologo /codepage:65001 /target:winexe "/out:$tmpExe" "$helperSource" | Out-Null
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmpExe)) {
    throw "helper build failed (csc exit $LASTEXITCODE)"
  }

  for ($i = 0; $i -lt 20; $i++) {
    try {
      Move-Item -Force $tmpExe $helperExe
      Write-Output "built: $helperExe"
      return
    } catch {
      Start-Sleep -Milliseconds 250
    }
  }
  throw "cannot replace $helperExe (still in use?)"
}

Initialize-HelperExe

# 参数序（FinanceAgentStackWatchdog.cs）：python 脚本 日志路径 [透传 python 参数...]
$action = New-ScheduledTaskAction -Execute $helperExe `
  -Argument "`"$pythonExe`" `"$stableScript`" `"$taskLog`" --repo-root `"$RepoRoot`""

$triggerLogon = New-ScheduledTaskTrigger -AtLogOn
$triggerEvery = New-ScheduledTaskTrigger -Once -At (Get-Date) `
  -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) `
  -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask -TaskName $TaskName -Action $action `
  -Trigger @($triggerLogon, $triggerEvery) -Settings $settings `
  -Description '栈看门狗（incident 055）：每 5 分钟探活 /api/health，连续失败按引擎/compose/restart 分级自愈' -Force | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName
Write-Output "registered: $($info.TaskName) state=$($info.State)"
