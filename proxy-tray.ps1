# Bandeja do proxy da Capri (Gemini).
# - Liga o proxy (gemini_proxy.py, porta 8787) se ele nao estiver rodando; se ja estiver, apenas o adota.
# - Icone na bandeja: verde = proxy ativo, vermelho = parado.
# - Clique no icone (ou menu): mostrar/ocultar a janela de log. O X da janela so oculta.
# - Menu: Reiniciar proxy, Abrir calls.log, Fechar proxy e sair.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$dir     = $PSScriptRoot
$py      = (Get-Command pythonw.exe -ErrorAction Stop).Source
$proxy   = Join-Path $dir 'gemini_proxy.py'
$logFile = Join-Path $dir 'calls.log'
$port    = 8787

# uma unica bandeja por vez
$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\CapriProxyTray', [ref]$created)
if (-not $created) { exit }

function Get-ProxyPid {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.OwningProcess } else { return $null }
}
function Start-Proxy {
    if (Get-ProxyPid) { return }
    Start-Process -FilePath $py -ArgumentList '-I', ('"' + $proxy + '"') -WorkingDirectory $dir -WindowStyle Hidden | Out-Null
    for ($i = 0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 250; if (Get-ProxyPid) { break } }
}
function Stop-Proxy {
    $p = Get-ProxyPid
    if ($p) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
}

function New-CircleIcon([bool]$on) {
    $bmp = New-Object System.Drawing.Bitmap 32, 32
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    if ($on) { $col = [System.Drawing.Color]::FromArgb(255, 0, 190, 120) } else { $col = [System.Drawing.Color]::FromArgb(255, 215, 45, 70) }
    $brush = New-Object System.Drawing.SolidBrush $col
    $g.FillEllipse($brush, 1, 1, 30, 30)
    $font = New-Object System.Drawing.Font('Segoe UI', 18, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $sf = New-Object System.Drawing.StringFormat
    $sf.Alignment = [System.Drawing.StringAlignment]::Center
    $sf.LineAlignment = [System.Drawing.StringAlignment]::Center
    $g.DrawString('C', $font, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF 0, 1, 32, 32), $sf)
    $g.Dispose()
    return [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
}
$iconOn  = New-CircleIcon $true
$iconOff = New-CircleIcon $false

# ---------- janela de log ----------
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Proxy da Capri (Gemini) - log'
$form.Size = New-Object System.Drawing.Size(960, 480)
$form.StartPosition = 'CenterScreen'
$form.Icon = $iconOn
$box = New-Object System.Windows.Forms.RichTextBox
$box.Dock = 'Fill'
$box.ReadOnly = $true
$box.BackColor = [System.Drawing.Color]::FromArgb(18, 18, 22)
$box.ForeColor = [System.Drawing.Color]::FromArgb(220, 220, 225)
$box.Font = New-Object System.Drawing.Font('Consolas', 10)
$box.WordWrap = $false
$form.Controls.Add($box)
$script:allowExit = $false
$form.Add_FormClosing({
    param($s, $e)
    if (-not $script:allowExit) { $e.Cancel = $true; $s.Hide() }
})

function Add-Line([string]$text, [System.Drawing.Color]$color) {
    $box.SelectionStart = $box.TextLength
    $box.SelectionColor = $color
    $box.AppendText($text + "`r`n")
    if ($box.Lines.Count -gt 600) { $box.Lines = $box.Lines | Select-Object -Last 400 }
    $box.SelectionStart = $box.TextLength
    $box.ScrollToCaret()
}
function Format-Entry($j) {
    if ($j.PSObject.Properties.Name -contains 'probe') {
        return @(('{0}  teste do modelo {1} -> {2} em {3}s' -f $j.t, $j.probe, $j.status, $j.sec), 'gray')
    }
    if ($j.PSObject.Properties.Name -contains 'descoberta_modelos') {
        return @(('{0}  modelos encontrados: {1}' -f $j.t, ($j.descoberta_modelos -join ', ')), 'gray')
    }
    if ($j.PSObject.Properties.Name -contains 'status') {
        $model = if ($j.model_used) { $j.model_used } else { $j.model }
        $reply = ("" + $j.reply) -replace '\s+', ' '
        if ($reply.Length -gt 110) { $reply = $reply.Substring(0, 110) + '...' }
        $kind = if ($j.status -eq 200) { 'ok' } else { 'err' }
        return @(('{0}  {1,5}s  HTTP {2}  {3}  | {4}' -f $j.t, $j.sec, $j.status, $model, $reply), $kind)
    }
    return $null
}
$colors = @{
    ok   = [System.Drawing.Color]::FromArgb(120, 230, 160)
    err  = [System.Drawing.Color]::FromArgb(255, 120, 130)
    gray = [System.Drawing.Color]::FromArgb(140, 140, 150)
}
$script:pos = 0
if (Test-Path $logFile) { $script:pos = [Math]::Max(0, (Get-Item $logFile).Length - 6000) }
$script:first = $true
function Read-NewLog {
    if (-not (Test-Path $logFile)) { return }
    try {
        $fs = New-Object System.IO.FileStream($logFile, 'Open', 'Read', 'ReadWrite')
        if ($fs.Length -lt $script:pos) { $script:pos = 0 }
        $fs.Seek($script:pos, 'Begin') | Out-Null
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $text = $sr.ReadToEnd()
        $script:pos = $fs.Position
        $sr.Dispose(); $fs.Dispose()
    } catch { return }
    $lines = $text -split "`n"
    if ($script:first) { $script:first = $false; if ($lines.Count -gt 1) { $lines = $lines[1..($lines.Count - 1)] } }
    foreach ($ln in $lines) {
        $ln = $ln.Trim()
        if (-not $ln) { continue }
        try { $j = $ln | ConvertFrom-Json } catch { continue }
        $r = Format-Entry $j
        if ($r) { Add-Line $r[0] $colors[$r[1]] }
    }
}

# ---------- bandeja ----------
$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = $iconOff
$ni.Visible = $true
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$miStatus = $menu.Items.Add('Proxy: verificando...'); $miStatus.Enabled = $false
$miToggle = $menu.Items.Add('Mostrar / ocultar janela de log')
$miRestart = $menu.Items.Add('Reiniciar proxy')
$miOpenLog = $menu.Items.Add('Abrir calls.log')
$menu.Items.Add('-') | Out-Null
$miExit = $menu.Items.Add('Fechar proxy e sair')
$ni.ContextMenuStrip = $menu

function Toggle-Window {
    if ($form.Visible) { $form.Hide() } else { $form.Show(); $form.WindowState = 'Normal'; $form.Activate(); $box.ScrollToCaret() }
}
$ni.Add_MouseClick({ param($s, $e) if ($e.Button -eq 'Left') { Toggle-Window } })
$miToggle.Add_Click({ Toggle-Window })
$miOpenLog.Add_Click({ if (Test-Path $logFile) { Start-Process notepad.exe $logFile } })
$miRestart.Add_Click({
    Add-Line ((Get-Date -Format 'HH:mm:ss') + '  reiniciando o proxy...') $colors.gray
    Stop-Proxy; Start-Sleep -Milliseconds 700; Start-Proxy
})
$miExit.Add_Click({
    $script:allowExit = $true
    Stop-Proxy
    $timer.Stop()
    $ni.Visible = $false
    $ni.Dispose()
    [System.Windows.Forms.Application]::Exit()
})

function Update-State {
    $up = [bool](Get-ProxyPid)
    if ($up) { $ni.Icon = $iconOn;  $miStatus.Text = "Proxy: ativo (porta $port)"; $ni.Text = 'Proxy da Capri: ativo' }
    else     { $ni.Icon = $iconOff; $miStatus.Text = 'Proxy: PARADO';              $ni.Text = 'Proxy da Capri: PARADO' }
}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 1500
$timer.Add_Tick({ Update-State; if ($form.Visible) { Read-NewLog } else { Read-NewLog } })

Start-Proxy
Update-State
Add-Line ((Get-Date -Format 'HH:mm:ss') + '  bandeja iniciada. Clique no icone para mostrar/ocultar esta janela.') $colors.gray
Read-NewLog
$timer.Start()
$ctx = New-Object System.Windows.Forms.ApplicationContext
[System.Windows.Forms.Application]::Run($ctx)
$mutex.ReleaseMutex()
