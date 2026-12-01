# Jarvis-PC-Agent beim Anmelden automatisch starten (ohne Fenster).
#
#   powershell -ExecutionPolicy Bypass -File scripts\install-pc-agent.ps1            # einrichten und starten
#   powershell -ExecutionPolicy Bypass -File scripts\install-pc-agent.ps1 -Remove    # wieder entfernen
#   powershell -ExecutionPolicy Bypass -File scripts\install-pc-agent.ps1 -NurLeiser # nur der Leiser-Dienst
#
# -NurLeiser (seit 26.11.2026): nur Tunnel + PC-Programme leiser, solange ein Satellit im Wohnzimmer zuhoert,
# und die Meldung "PC spielt Ton". Kein HUD, kein Browser, keine Grafikkarte. Verknuepfung "Jarvis Leiser-Dienst".
#
# Legt eine Verknuepfung im Autostart-Ordner dieses Benutzers an (keine Adminrechte). Der Agent baut den
# SSH-Tunnel zum Jarvis-Server auf und stellt Lautstaerke, Fenster, Bildschirm und die Grafikkarte bereit
# (agent\pc_agent.py). Ein alter Autostart "Jarvis.lnk" (start-jarvis.bat) wird dabei nach
# "Jarvis.lnk.alt" im Projektordner verschoben: Jarvis selbst laeuft jetzt auf dem Server.
param([switch]$Remove, [switch]$NurLeiser)

$root = Split-Path -Parent $PSScriptRoot
$startup = [Environment]::GetFolderPath("Startup")
$link = Join-Path $startup "Jarvis PC-Agent.lnk"
$duckLink = Join-Path $startup "Jarvis Leiser-Dienst.lnk"

if ($Remove) {
    Remove-Item $link -ErrorAction SilentlyContinue
    Remove-Item $duckLink -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process |
        Where-Object { $_.CommandLine -match "pc_agent\.py" -or ($_.Name -eq "ssh.exe" -and $_.CommandLine -match ":8740:") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Write-Host "PC-Agent entfernt."
    return
}

$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
$agent = Join-Path $root "agent\pc_agent.py"
if (-not (Test-Path $pyw)) { throw "pythonw.exe nicht gefunden: $pyw" }
if (-not (Test-Path $agent)) { throw "agent\pc_agent.py nicht gefunden: $agent" }

$old = Join-Path $startup "Jarvis.lnk"
if (Test-Path $old) { Move-Item $old (Join-Path $root "Jarvis.lnk.alt") -Force }

$agentArgs = "`"$agent`""
$target = $link
$what = "Jarvis PC-Agent: Tunnel zum Jarvis-Server, PC-Funktionen, Grafikkarte"
if ($NurLeiser) {
    $agentArgs = "`"$agent`" --nur-leiser"
    $target = $duckLink
    $what = "Jarvis Leiser-Dienst: PC-Programme leiser, solange Jarvis im Wohnzimmer zuhoert"
    Remove-Item $link -ErrorAction SilentlyContinue      # nie beide: nur ein Agent pro PC
} else {
    Remove-Item $duckLink -ErrorAction SilentlyContinue
}
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($target)
$s.TargetPath = $pyw
$s.Arguments = $agentArgs
$s.WorkingDirectory = $root
$s.Description = $what
$s.Save()

$running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "pc_agent\.py" }
if (-not $running) { Start-Process -FilePath $pyw -ArgumentList $agentArgs -WorkingDirectory $root }
Write-Host "$what - startet bei der Anmeldung. Log: logs\pc-agent.log"
