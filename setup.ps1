param(
    [switch]$PrepareOnly,
    [switch]$SkipModelDownload,
    [switch]$SkipDriveDesktop,
    [string]$InboxDir,
    [switch]$NoAutostart,
    [ValidateSet('', 'codex', 'claude', 'opencode', 'custom')]
    [string]$Harness = ''
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# Windows limits paths to 260 characters unless long paths are enabled. Python packages in
# .venv add up to ~150 characters, so a deeply nested folder makes the install fail midway.
$longPaths = (Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -ErrorAction SilentlyContinue).LongPathsEnabled
if ($PSScriptRoot.Length -gt 100 -and $longPaths -ne 1) {
    throw "La carpeta del programa tiene una ruta demasiado larga ($($PSScriptRoot.Length) caracteres). Muévela a una ruta corta, por ejemplo C:\ReelSkillFactory, y repite ./setup.ps1."
}

function Refresh-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machine, $userPath, $env:Path) -join ';'
}

function Install-WingetPackage {
    param([string]$PackageId)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "Falta WinGet para instalar $PackageId. Instala 'App Installer' desde Microsoft Store y repite ./setup.ps1."
    }
    Write-Host "Instalando $PackageId..."
    & winget install --id $PackageId --exact --source winget --no-upgrade `
        --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "No se pudo instalar $PackageId con WinGet (código $LASTEXITCODE)."
    }
    Refresh-SessionPath
}

function Add-CodexDesktopPath {
    # Codex Desktop (winget OpenAI.Codex) keeps codex.exe in a versioned folder that is not on PATH.
    $root = Join-Path $env:LOCALAPPDATA 'OpenAI\Codex\bin'
    if (-not (Test-Path -LiteralPath $root)) { return }
    $cli = Get-ChildItem -LiteralPath $root -Directory |
        ForEach-Object { Get-Item -LiteralPath (Join-Path $_.FullName 'codex.exe') -ErrorAction SilentlyContinue } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($cli) { $env:Path = $cli.DirectoryName + ';' + $env:Path }
}

function Ensure-Tool {
    param([string]$Name, [string]$PackageId)
    if ($Name -eq 'codex' -and -not (Get-Command codex -ErrorAction SilentlyContinue)) { Add-CodexDesktopPath }
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        Install-WingetPackage $PackageId
        if ($Name -eq 'codex') { Add-CodexDesktopPath }
        if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
            throw "$PackageId se instaló, pero $Name no aparece en PATH. Abre otra terminal y repite ./setup.ps1."
        }
    }
    & $Name --version | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "$Name está instalado, pero no se pudo ejecutar."
    }
}

function Find-Python {
    $candidates = @(
        @{ Name = 'py'; Prefix = @('-3.11') },
        @{ Name = 'py'; Prefix = @('-3.12') },
        @{ Name = 'python3.11'; Prefix = @() },
        @{ Name = 'python3.12'; Prefix = @() },
        @{ Name = 'python'; Prefix = @() }
    )
    # Python managed by uv (common among developers) is not always registered with the py launcher.
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        foreach ($wanted in @('3.11', '3.12')) {
            $found = Invoke-Probe { & uv python find $wanted 2>$null }
            if ($found) { $candidates += @{ Name = ([string]$found).Trim(); Prefix = @() } }
        }
    }
    foreach ($candidate in $candidates) {
        $command = Get-Command $candidate.Name -ErrorAction SilentlyContinue
        if (-not $command) { continue }
        $arguments = @($candidate.Prefix) + @('-c', 'import sys; print(*sys.version_info[:2], sep=chr(46))')
        $version = Invoke-Probe { & $command.Source @arguments 2>$null }
        if ($version -in @('3.11', '3.12')) {
            return @{ Command = $command.Source; Prefix = @($candidate.Prefix) }
        }
    }
    return $null
}

function Invoke-Probe {
    # A failed probe (e.g. "py -3.11" when that version is missing) writes to stderr.
    # With $ErrorActionPreference = 'Stop', Windows PowerShell 5.1 turns that into a
    # terminating error even when redirected, which aborted the whole installer.
    param([scriptblock]$Probe)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Probe
        if ($LASTEXITCODE -eq 0) { return $output }
        return $null
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $previous
    }
}

$python = Find-Python
if (-not $python) {
    Install-WingetPackage 'Python.Python.3.11'
    $python = Find-Python
    if (-not $python) {
        throw 'Python 3.11 se instaló, pero no está disponible todavía. Abre otra terminal y repite ./setup.ps1.'
    }
}

$preflight = @($python.Prefix) + @('-m', 'reel_skill_factory', 'doctor', '--preinstall')
& $python.Command @preflight
if ($LASTEXITCODE -ne 0) { throw 'Falló el diagnóstico inicial.' }
$diskCheck = @($python.Prefix) + @('-c', 'import shutil,sys; sys.exit(0 if shutil.disk_usage(chr(46)).free >= 3*1024**3 else 1)')
& $python.Command @diskCheck
if ($LASTEXITCODE -ne 0) { throw 'Se necesitan al menos 3 GB libres para instalar Whisper y su modelo.' }

# ---- coding agent (harness): -Harness, existing config, first CLI found, then ask ----
if (-not $PrepareOnly) {
$configPath = Join-Path $PSScriptRoot 'config.local.json'
if (-not $Harness -and (Test-Path -LiteralPath $configPath)) {
    $existing = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    if ($existing.PSObject.Properties.Name -contains 'harness') { $Harness = $existing.harness }
}
if (-not $Harness) {
    foreach ($candidate in @('codex', 'claude', 'opencode')) {
        if (Get-Command $candidate -ErrorAction SilentlyContinue) { $Harness = $candidate; break }
    }
}
if (-not $Harness) {
    if ([Console]::IsInputRedirected) {
        throw 'No se encontró ningún agente de código. Indica uno con -Harness codex|claude|opencode|custom.'
    }
    Write-Host '¿Qué agente de código usarás?  1) Codex  2) Claude Code  3) OpenCode  4) Otro (custom)'
    $choice = Read-Host 'Elige 1-4'
    $Harness = @{ '1' = 'codex'; '2' = 'claude'; '3' = 'opencode'; '4' = 'custom' }[$choice]
    if (-not $Harness) { throw 'Opción no válida.' }
}
if (@('codex', 'claude', 'opencode', 'custom') -notcontains $Harness) { throw "Agente no soportado: $Harness" }
Write-Host "Agente de código: $Harness"
switch ($Harness) {
    'codex' { Ensure-Tool 'codex' 'OpenAI.Codex' }
    'claude' {
        if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
            throw 'Falta Claude Code. Instálalo según https://code.claude.com/docs, ejecuta claude una vez y repite ./setup.ps1.'
        }
    }
    'opencode' {
        if (-not (Get-Command opencode -ErrorAction SilentlyContinue)) {
            throw 'Falta OpenCode. Instálalo según https://opencode.ai/docs, configura un proveedor y repite ./setup.ps1.'
        }
    }
    'custom' { Write-Host 'Agente personalizado: define harness_command en config.local.json al terminar (ver README).' }
}

if (-not $SkipDriveDesktop) {
    $driveLocation = Join-Path $env:ProgramFiles 'Google\Drive File Stream'
    if (-not (Test-Path -LiteralPath $driveLocation)) {
        Install-WingetPackage 'Google.GoogleDrive'
    }
}

}

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    $venvArgs = @($python.Prefix) + @('-m', 'venv', '.venv')
    & $python.Command @venvArgs
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear .venv.' }
}
& $venvPython -c 'import sys; assert sys.version_info[:2] in ((3, 11), (3, 12))'
if ($LASTEXITCODE -ne 0) { throw 'El .venv existente usa una versión incompatible de Python; revísalo antes de repetir.' }
& $venvPython -m pip install --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron instalar las dependencias Python.' }
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Hay dependencias incompatibles. Conserva este mensaje y vuelve a ejecutar la preparación.' }
$runtimeArgs = @('scripts/prepare_runtime.py')
if ($SkipModelDownload) { $runtimeArgs += '--skip-model' }
& $venvPython @runtimeArgs
if ($LASTEXITCODE -ne 0) { throw 'No se pudo preparar FFmpeg o Whisper.' }
& $venvPython scripts/smoke_runtime.py
if ($LASTEXITCODE -ne 0) { throw 'Las dependencias se instalaron, pero falló la prueba de video/OCR.' }
if ($PrepareOnly) {
    Write-Host 'Dependencias preparadas y comprobadas. No se configuraron cuentas, carpeta ni inicio automático.'
    Write-Host 'Para completar la instalación, ejecuta setup.ps1 sin -PrepareOnly y sigue EMPIEZA-AQUI.md.'
    exit 0
}

if (-not $InboxDir) {
    $existingConfig = Join-Path $PSScriptRoot 'config.local.json'
    if (Test-Path -LiteralPath $existingConfig) {
        $InboxDir = (Get-Content -LiteralPath $existingConfig -Raw | ConvertFrom-Json).inbox_dir
    } elseif ([Console]::IsInputRedirected) {
        throw 'Indica la carpeta sincronizada con -InboxDir "RUTA" para completar la instalación.'
    } else {
        Write-Host 'Abre Google Drive para escritorio, inicia sesión y elige o crea una carpeta para recibir videos.'
        $InboxDir = Read-Host 'Pega aquí la ruta de esa carpeta EN ESTE COMPUTADOR'
    }
}
& $venvPython -m reel_skill_factory configure --inbox $InboxDir --harness $Harness
if ($LASTEXITCODE -ne 0) { throw 'No se pudo configurar la carpeta de entrada.' }

# codex prints its login status on stderr; probe it without letting PowerShell 5.1 abort.
$codexReady = ($Harness -ne 'codex') -or ($null -ne (Invoke-Probe { & codex login status 2>&1 }))
if (-not $codexReady) {
    if ([Console]::IsInputRedirected) {
        throw 'Inicia sesión con codex login y repite el instalador.'
    }
    Write-Host 'Se abrirá el inicio de sesión de Codex; vuelve aquí al terminar.'
    & codex login
    if ($LASTEXITCODE -ne 0) { throw 'No se completó el inicio de sesión de Codex.' }
}
& $venvPython -m reel_skill_factory doctor
if ($LASTEXITCODE -ne 0) { throw 'El diagnóstico detectó un requisito pendiente; revisa las líneas FALTA.' }
if (-not $NoAutostart) {
    & (Join-Path $PSScriptRoot 'scripts\install-windows-task.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo instalar el inicio automático.' }
}
if ($NoAutostart) {
    Write-Host 'Dependencias y configuración listas; el inicio automático se omitió.'
    Write-Host 'Inicia .venv\Scripts\python.exe -m reel_skill_factory watch y .venv\Scripts\python.exe -m reel_skill_factory vault --serve, o repite el instalador sin -NoAutostart.'
} else {
    Write-Host 'Instalación terminada. Sube un video a la carpeta elegida y abre la Bóveda de Skills desde el escritorio.'
}
