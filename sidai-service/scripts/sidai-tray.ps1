# SIDAI Endpoint Agent - Optional System Tray Controller (Admin/IT)
# Zero dependencies: uses built-in Windows .NET WinForms NotifyIcon.
# Regular client PCs run headless without this tray (anti-tamper).

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ServiceName = 'PortalSifastAgent'
$DataDir = Join-Path $env:ProgramData 'PortalSifast Agent'
$CfgPath = Join-Path $DataDir 'config.json'
$LogDir = Join-Path $DataDir 'logs'

function New-StatusIcon {
    param([System.Drawing.Color]$Color)
    $bmp = New-Object System.Drawing.Bitmap 16, 16
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $bg = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 19, 29, 40))
    $g.FillEllipse($bg, 0, 0, 15, 15)
    $fg = New-Object System.Drawing.SolidBrush $Color
    $g.FillEllipse($fg, 3, 3, 9, 9)
    $bg.Dispose()
    $fg.Dispose()
    $g.Dispose()
    return [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
}

function Invoke-ServiceAction {
    param([ValidateSet('start', 'stop', 'restart')][string]$Action)
    $cmd = switch ($Action) {
        'start'   { "Start-Service -Name '$ServiceName'" }
        'stop'    { "Stop-Service -Name '$ServiceName' -Force" }
        'restart' { "Restart-Service -Name '$ServiceName' -Force" }
    }
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    try {
        if ($isAdmin) {
            Invoke-Expression $cmd
        } else {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden -ArgumentList @('-NoProfile', '-Command', $cmd) -Wait
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Gagal $Action service: $($_.Exception.Message)", 'SIDAI Agent Tray', 'OK', 'Warning') | Out-Null
    }
    Update-TrayState
}

$iconRunning = New-StatusIcon ([System.Drawing.Color]::FromArgb(255, 34, 197, 94))
$iconStopped = New-StatusIcon ([System.Drawing.Color]::FromArgb(255, 255, 92, 92))
$iconMissing = New-StatusIcon ([System.Drawing.Color]::FromArgb(255, 245, 158, 11))

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $iconMissing
$tray.Text = 'SIDAI Agent'
$tray.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$itemStatus = $menu.Items.Add('Status: Memeriksa...')
$itemStatus.Enabled = $false
$menu.Items.Add('-') | Out-Null
$itemStart = $menu.Items.Add('Start Service')
$itemStop = $menu.Items.Add('Stop Service')
$itemRestart = $menu.Items.Add('Restart Service')
$menu.Items.Add('-') | Out-Null
$itemOpenWeb = $menu.Items.Add('Buka Dashboard SIDAI')
$itemOpenLog = $menu.Items.Add('Buka Folder Log')
$menu.Items.Add('-') | Out-Null
$itemExit = $menu.Items.Add('Tutup Icon Tray')
$tray.ContextMenuStrip = $menu

function Update-TrayState {
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($null -eq $svc) {
        $tray.Icon = $iconMissing
        $tray.Text = 'SIDAI Agent - Belum Terpasang'
        $itemStatus.Text = 'Status: Belum Terpasang'
        $itemStart.Enabled = $false
        $itemStop.Enabled = $false
        $itemRestart.Enabled = $false
    } elseif ($svc.Status -eq 'Running') {
        $tray.Icon = $iconRunning
        $tray.Text = 'SIDAI Agent - Running'
        $itemStatus.Text = 'Status: Running (Aktif)'
        $itemStart.Enabled = $false
        $itemStop.Enabled = $true
        $itemRestart.Enabled = $true
    } else {
        $tray.Icon = $iconStopped
        $tray.Text = "SIDAI Agent - $($svc.Status)"
        $itemStatus.Text = "Status: $($svc.Status)"
        $itemStart.Enabled = $true
        $itemStop.Enabled = $false
        $itemRestart.Enabled = $true
    }
}

$itemStart.Add_Click({ Invoke-ServiceAction 'start' })
$itemStop.Add_Click({ Invoke-ServiceAction 'stop' })
$itemRestart.Add_Click({ Invoke-ServiceAction 'restart' })
$itemOpenLog.Add_Click({
    if (Test-Path $LogDir) { Start-Process 'explorer.exe' $LogDir }
    else { [System.Windows.Forms.MessageBox]::Show("Folder log belum ada: $LogDir", 'SIDAI Agent Tray') | Out-Null }
})
$itemOpenWeb.Add_Click({
    $url = 'http://localhost:5100'
    if (Test-Path $CfgPath) {
        try {
            $cfg = Get-Content -Path $CfgPath -Raw | ConvertFrom-Json
            if ($cfg.server) { $url = $cfg.server }
        } catch {}
    }
    Start-Process $url
})
$itemExit.Add_Click({
    $timer.Stop()
    $tray.Visible = $false
    $tray.Dispose()
    [System.Windows.Forms.Application]::Exit()
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 3000
$timer.Add_Tick({ Update-TrayState })
Update-TrayState
$timer.Start()

[System.Windows.Forms.Application]::Run()
