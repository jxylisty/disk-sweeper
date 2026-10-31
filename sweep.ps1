# DiskSweeper 计划任务入口：静默体检，磁盘低于阈值才干活并通知。
# 由计划任务 "DiskSweeperWeekly" 每周日 19:00 调用（python sweep.py schedule 注册）。
$ErrorActionPreference = "SilentlyContinue"
# 让子进程 Python 的 UTF-8 输出按 UTF-8 解码，否则日志里中文会是 GBK 乱码
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$log  = Join-Path $repo "logs\sweep_task.log"
$py   = (Get-Command python).Source

function Write-Log([string]$msg) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $log -Value "$ts  $msg" -Encoding UTF8
}

function Show-Toast([string]$title, [string]$text) {
    # Win10/11 原生 toast（无需 BurntToast），失败则退回消息框
    try {
        $appId = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
        $texts = $xml.GetElementsByTagName("text")
        $texts.Item(0).AppendChild($xml.CreateTextNode($title)) | Out-Null
        $texts.Item(1).AppendChild($xml.CreateTextNode($text)) | Out-Null
        $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    } catch {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show($text, $title) | Out-Null
    }
}

New-Item -ItemType Directory -Force -Path (Join-Path $repo "logs") | Out-Null
Write-Log "=== task start ==="

# ---- 阈值门：健康则静默退出 ----
$cfg = Join-Path $repo "sweep.ini"
$threshold = 20.0
if (Test-Path $cfg) {
    $m = Select-String -Path $cfg -Pattern "^\s*threshold_gb\s*=\s*([\d.]+)"
    if ($m) { $threshold = [double]$m.Matches[0].Groups[1].Value }
}
$drives = @("C", "D", "E", "F")
if (Test-Path $cfg) {
    $m = Select-String -Path $cfg -Pattern "^\s*drives\s*=\s*(.+)$"
    if ($m) { $drives = ($m.Matches[0].Groups[1].Value -split ",") | ForEach-Object { $_.Trim().ToUpper() } | Where-Object { $_ } }
}

$low = @()
$info = @()
foreach ($d in $drives) {
    $v = Get-PSDrive $d -ErrorAction SilentlyContinue
    if (-not $v) { continue }
    $freeGb = [math]::Round($v.Free / 1GB, 1)
    $info += "${d}: ${freeGb}G free"
    if ($v.Free / 1GB -lt $threshold) { $low += $d }
}
Write-Log ("doctor: " + ($info -join " | ") + " threshold=${threshold}G low=" + ($(if ($low) { $low -join "," } else { "none" })))

if (-not $low) { Write-Log "healthy, exit silently"; exit 0 }

# ---- 白名单静默清理（无确认；规则全部来自 cleaners.ini 白名单）----
Write-Log "low disks: $($low -join ','). running silent clean..."
$out = & $py (Join-Path $repo "sweep.py") clean --yes --quiet 2>&1
Write-Log ($out | Select-Object -Last 8 | Out-String).Trim()

# ---- 清理后复查，仍低才弹通知 ----
$stillLow = @()
foreach ($d in $low) {
    $v = Get-PSDrive $d -ErrorAction SilentlyContinue
    if ($v -and $v.Free / 1GB -lt $threshold) { $stillLow += "${d}=$([math]::Round($v.Free/1GB,1))G" }
}
if ($stillLow) {
    Write-Log "still low after clean: $($stillLow -join ', ')"
    Show-Toast "DiskSweeper 磁盘告警" "自动清理后仍然偏低：$($stillLow -join '，')。建议运行 sweep scan 看大头报告。"
    & $py (Join-Path $repo "sweep.py") scan $low[0] | Out-File (Join-Path $repo "reports\auto_scan.md") -Encoding UTF8
} else {
    Write-Log "clean freed enough space, all back above threshold"
    Show-Toast "DiskSweeper 自动清理完成" ("已清理白名单缓存，剩余空间恢复：$($info -join '，')")
}
Write-Log "=== task end ==="
