# ===== Planovac trati - vytvoreni ikony a zastupce na plose (Windows) =====
# Pouziti (cmd nebo PowerShell):
#   powershell -NoProfile -ExecutionPolicy Bypass -Command "iex ((irm 'https://raw.githubusercontent.com/Tomasraketak/PlanovacTrati/main/zastupce.ps1') -join [Environment]::NewLine)"
# Nepovinne promenne prostredi:
#   PLANOVAC_DIR     vlastni slozka programu (vychozi %USERPROFILE%\PlanovacTrati)
#   PLANOVAC_BRANCH  vetev repozitare (vychozi main)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13 } catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}

$RepoRaw = 'https://raw.githubusercontent.com/Tomasraketak/PlanovacTrati'
$Vetev = if ($env:PLANOVAC_BRANCH) { $env:PLANOVAC_BRANCH } else { 'main' }
$Nazev = "Pl$([char]0x00E1)nova$([char]0x010D) trat$([char]0x00ED)"

# Pomocne soubory zastupce (ikona + spoustec) ulozime do %LOCALAPPDATA%\PlanovacTrati,
# aby cilova slozka repozitare (%USERPROFILE%\PlanovacTrati) zustala pred prvnim git clone prazdna.
$BaseApp = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { [Environment]::GetFolderPath('LocalApplicationData') }
$LauncherDir = Join-Path $BaseApp 'PlanovacTrati'
New-Item -ItemType Directory -Force -Path $LauncherDir | Out-Null

# 1. Stahnout (nebo zkopirovat lokalni) ikonu planovac.ico
$Iko = Join-Path $LauncherDir 'planovac.ico'
$LokalniIko = $null
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'planovac.ico'))) {
    $LokalniIko = Join-Path $PSScriptRoot 'planovac.ico'
} elseif ($env:PLANOVAC_DIR -and (Test-Path (Join-Path $env:PLANOVAC_DIR 'planovac.ico'))) {
    $LokalniIko = Join-Path $env:PLANOVAC_DIR 'planovac.ico'
} elseif (Test-Path (Join-Path $env:USERPROFILE 'PlanovacTrati\planovac.ico')) {
    $LokalniIko = Join-Path $env:USERPROFILE 'PlanovacTrati\planovac.ico'
}

Write-Host '[Planovac] Pripravuji ikonu a zastupce na plose ...' -ForegroundColor Cyan
$ikoOk = $false
try {
    Invoke-WebRequest -UseBasicParsing -Uri "$RepoRaw/$Vetev/planovac.ico" -OutFile $Iko -TimeoutSec 20
    if ((Test-Path $Iko) -and ((Get-Item $Iko).Length -gt 0)) { $ikoOk = $true }
} catch {
    if ($LokalniIko) {
        Copy-Item -Path $LokalniIko -Destination $Iko -Force
        $ikoOk = $true
    }
}
if (-not $ikoOk -and $LokalniIko) {
    Copy-Item -Path $LokalniIko -Destination $Iko -Force
    $ikoOk = $true
}

# 2. Vytvorit spousteci skript, ktery pri kazdem dvojkliku stahne/aktualizuje repo a rovnou spusti program
$Launcher = Join-Path $LauncherDir 'spustit.ps1'
$DirLine = if ($env:PLANOVAC_DIR) { "`$env:PLANOVAC_DIR = '$($env:PLANOVAC_DIR.Replace("'", "''"))'" } else { '' }
$TargetDirExpr = if ($env:PLANOVAC_DIR) { "'$($env:PLANOVAC_DIR.Replace("'", "''"))'" } else { "Join-Path `$env:USERPROFILE 'PlanovacTrati'" }

$LauncherCode = @"
`$ErrorActionPreference = 'Continue'
`$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13 } catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}
try { `$Host.UI.RawUI.WindowTitle = 'Planovac trati' } catch {}
$DirLine
if (-not `$env:PLANOVAC_BRANCH) { `$env:PLANOVAC_BRANCH = '$Vetev' }
`$cil = $TargetDirExpr
`$lokalniStart = Join-Path `$cil 'start.ps1'
`$cacheStart = Join-Path `$PSScriptRoot 'start_latest.ps1'
`$rawUrl = '$RepoRaw/' + `$env:PLANOVAC_BRANCH + '/start.ps1'
`$psExe = Join-Path `$env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
`$skriptCesta = `$null

Write-Host '[Planovac] Kontroluji aktualizace a spoustim Planovac trati ...' -ForegroundColor Cyan
try {
    Invoke-WebRequest -UseBasicParsing -Uri `$rawUrl -OutFile `$cacheStart -TimeoutSec 15
    if ((Test-Path `$cacheStart) -and ((Get-Item `$cacheStart).Length -gt 0)) {
        `$skriptCesta = `$cacheStart
    }
} catch {
    # bez internetu nebo pri vypadku GitHubu pouzijeme lokalni verzi
}

if (-not `$skriptCesta) {
    if (Test-Path `$lokalniStart) {
        Write-Host '[Planovac] GitHub je momentalne nedostupny - spoustim lokalni verzi ...' -ForegroundColor Yellow
        `$skriptCesta = `$lokalniStart
    } elseif (Test-Path `$cacheStart) {
        `$skriptCesta = `$cacheStart
    } else {
        Write-Host '[Planovac] CHYBA: Nepodarilo se stahnout spousteci skript z GitHubu (zkontrolujte internet).' -ForegroundColor Red
        Write-Host ''
        Read-Host 'Stisknete Enter pro zavreni okna'
        exit 1
    }
}

& `$psExe -NoProfile -ExecutionPolicy Bypass -File `$skriptCesta
`$kod = `$LASTEXITCODE
if (`$kod -and `$kod -ne 0 -and `$kod -ne -1073741510) {
    Write-Host ''
    Read-Host 'Program skoncil s chybou. Stisknete Enter pro zavreni okna'
}
"@
Set-Content -Path $Launcher -Value $LauncherCode -Encoding UTF8

# 3. Vytvorit zastupce .lnk primo na skutecne Plose (funguje i s OneDrive / ceskymi Windows)
$Plocha = [Environment]::GetFolderPath('Desktop')
if (-not $Plocha -or -not (Test-Path $Plocha)) {
    $Plocha = Join-Path $env:USERPROFILE 'Desktop'
}
$LnkPath = Join-Path $Plocha "$Nazev.lnk"

$wsh = New-Object -ComObject WScript.Shell
$lnk = $wsh.CreateShortcut($LnkPath)
$lnk.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Launcher`""
$lnk.WorkingDirectory = $LauncherDir
$lnk.IconLocation = if ($ikoOk) { "$Iko,0" } else { "$env:SystemRoot\System32\shell32.dll,14" }
$lnk.Description = "$Nazev - stahne/aktualizuje repozitar a spusti aplikaci"
$lnk.Save()

Write-Host ''
Write-Host "[Planovac] Hotovo! Zastupce s ikonou byl vytvoren na plose:" -ForegroundColor Green
Write-Host "           $LnkPath" -ForegroundColor White
Write-Host '[Planovac] Dvojklikem na ikonu se program sam stahne/aktualizuje a rovnou spusti.' -ForegroundColor Cyan
