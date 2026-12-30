# Starts bazelik on the PC itself: bazelik.cmd <command> [arguments]
#
#   setup            install WSL2 and the distribution, then everything the builds need
#   shell [project]  open a terminal in the distribution, in a project's checkout
#   phone            show the connected iPhone; say what is missing to reach it
#   install [ipa]    install a signed .ipa on it (by default the last one "sign" made)
#   (others)         passed to bazelik.py inside the distribution; "bazelik.cmd --help" lists them
#
# "identity", "profile" and "sdk" take a Windows path. What "build" and "sign" make lands in the "out" folder.
# Every run first copies this folder into the distribution, so an edit here takes effect at once.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$env:WSL_UTF8 = '1'
$here = Split-Path -Parent $PSScriptRoot
$config = Get-Content (Join-Path $here 'bazelik.json') -Raw | ConvertFrom-Json
$distro = $config.distro
$user = $config.wsl_user
$app = $config.root + '/app'
$wsl = 'C:\Program Files\WSL\wsl.exe'

function Test-Distro {
    if (-not (Test-Path $wsl)) { return $false }
    $names = & $wsl --list --quiet 2>$null
    return ($names -contains $distro)
}

function Invoke-Checked([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

function Send-App {
    # Through a file: PowerShell 5.1 re-encodes what it pipes between programs.
    $archive = [IO.Path]::GetTempFileName()
    try {
        & "$env:SystemRoot\System32\tar.exe" -cf $archive --exclude=.git --exclude=out --exclude=tools --exclude=__pycache__ --exclude=*.local.* --exclude=.DS_Store -C $here .
        Invoke-Checked 'packing bazelik'
        $script = "set -e; rm -rf $app.new; mkdir -p $app.new; tar xf - -C $app.new; rm -rf $app; mv $app.new $app"
        $process = Start-Process $wsl -ArgumentList "-d $distro -u $user --cd / --exec bash -c `"$script`"" `
            -RedirectStandardInput $archive -NoNewWindow -Wait -PassThru
        if ($process.ExitCode -ne 0) { throw "copying bazelik into the distribution failed (exit $($process.ExitCode))" }
    } finally {
        Remove-Item -LiteralPath $archive
    }
}

function Invoke-App([string]$as, [string[]]$arguments) {
    & $wsl -d $distro -u $as --cd "/home/$user" --exec python3 -W ignore -B "$app/bazelik.py" @arguments
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Install-Wsl {
    $features = 'VirtualMachinePlatform', 'Microsoft-Windows-Subsystem-Linux'
    $restart = $false
    foreach ($feature in $features) {
        if ((Get-WindowsOptionalFeature -Online -FeatureName $feature).State -ne 'Enabled') {
            $restart = (Enable-WindowsOptionalFeature -Online -FeatureName $feature -All -NoRestart -WarningAction SilentlyContinue).RestartNeeded -or $restart
        }
    }
    if (-not (Test-Path $wsl)) {
        $release = Invoke-RestMethod https://api.github.com/repos/microsoft/WSL/releases/latest
        $asset = $release.assets | Where-Object name -match 'x64\.msi$' | Select-Object -First 1
        $msi = Join-Path $env:TEMP $asset.name
        Invoke-WebRequest $asset.browser_download_url -OutFile $msi -UseBasicParsing
        $signature = Get-AuthenticodeSignature $msi
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
            throw "The WSL package is not signed by Microsoft: $msi"
        }
        $process = Start-Process msiexec.exe -ArgumentList '/i', "`"$msi`"", '/qn', '/norestart' -Wait -PassThru
        if ($process.ExitCode -notin 0, 3010) { throw "Installing WSL failed (exit $($process.ExitCode))" }
    }
    if ($restart) {
        Write-Host 'Windows features for WSL2 are on. Restart Windows, then run "bazelik.cmd setup" again.'
        exit 3010
    }
}

function Install-Distro {
    $settings = Join-Path $env:USERPROFILE '.wslconfig'
    if (-not (Test-Path $settings)) {
        $memory = [math]::Floor((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB * 0.8)
        Set-Content -Encoding ascii $settings "[wsl2]`r`nmemory=${memory}GB`r`nvmIdleTimeout=-1`r`nguiApplications=false`r`n"
        & $wsl --shutdown
    }
    if (-not (Test-Distro)) {
        # The builds take about 100 GB: the fixed drive with the most room.
        $drive = Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' -and $_.FileSystem -eq 'NTFS' } |
            Sort-Object SizeRemaining -Descending | Select-Object -First 1
        if ($config.distro_folder) { $folder = $config.distro_folder } else { $folder = "$($drive.DriveLetter):\wsl\$distro" }
        & $wsl --install -d Ubuntu-24.04 --name $distro --location $folder --no-launch
        Invoke-Checked 'installing Ubuntu'
    }
    & $wsl -d $distro -u root --cd / --exec bash -c "id $user >/dev/null 2>&1 || useradd -m -s /bin/bash $user; mkdir -p $($config.root); chown ${user}: $($config.root)"
    Invoke-Checked 'creating the user'
}

# The distribution cannot see the Windows drives, so files go through its standard input and output.
function Send-File([string]$path) {
    $source = (Resolve-Path -LiteralPath $path).ProviderPath
    $remote = "/home/$user/inbox/" + ((Split-Path -Leaf $source) -replace '[^A-Za-z0-9._-]', '_')
    $script = "umask 077; mkdir -p /home/$user/inbox; cat > $remote"
    $process = Start-Process $wsl -ArgumentList "-d $distro -u $user --cd / --exec bash -c `"$script`"" `
        -RedirectStandardInput $source -NoNewWindow -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "sending $source failed (exit $($process.ExitCode))" }
    return $remote
}

function Receive-File([string]$remote) {
    $out = Join-Path $here 'out'
    New-Item -ItemType Directory -Force $out | Out-Null
    $target = Join-Path $out ($remote -replace '^.*/', '')
    $process = Start-Process $wsl -ArgumentList "-d $distro -u $user --cd / --exec cat $remote" `
        -RedirectStandardOutput "$target.partial" -NoNewWindow -Wait -PassThru
    if ($process.ExitCode -ne 0) { Remove-Item -LiteralPath "$target.partial"; throw "receiving $remote failed" }
    Move-Item -Force -LiteralPath "$target.partial" $target
    Write-Host $target
}

# pymobiledevice3 talks to the phone through Apple's Windows service. uv keeps it and its Python in "tools".
function Get-PhoneTool {
    $tools = Join-Path $here 'tools'
    $env:UV_TOOL_DIR = Join-Path $tools 'uv-tools'
    $env:UV_TOOL_BIN_DIR = Join-Path $tools 'bin'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $tools 'python'
    $env:UV_CACHE_DIR = Join-Path $tools 'cache'
    $env:PYTHONUTF8 = '1'
    $tool = Join-Path $env:UV_TOOL_BIN_DIR 'pymobiledevice3.exe'
    if (-not (Test-Path $tool)) {
        New-Item -ItemType Directory -Force $tools | Out-Null
        $archive = Join-Path $tools 'uv.zip'
        Invoke-WebRequest 'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip' -OutFile $archive -UseBasicParsing
        if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne '4599E5FCAB7F4EB1C1524C2EAD0A95F825971B5D32015CDC22477193B4B7E27F') { throw 'uv: unexpected checksum' }
        Expand-Archive -Force $archive (Join-Path $tools 'uv')
        Remove-Item -LiteralPath $archive
        # uv reports its progress on stderr, which PowerShell 5.1 would take for a failure.
        $ErrorActionPreference = 'Continue'
        & (Join-Path $tools 'uv\uv.exe') tool install --quiet --managed-python --python 3.13 'pymobiledevice3==11.84.0'
        $ErrorActionPreference = 'Stop'
        Invoke-Checked 'installing pymobiledevice3'
    }
    return $tool
}

function Test-AppleService {
    $client = New-Object Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', 27015); return $true } catch { return $false } finally { $client.Dispose() }
}

function Get-Phones([string]$tool) {
    if (-not (Test-AppleService)) {
        Write-Host 'Apple''s device service is not running. Install iTunes from https://www.apple.com/itunes/download/win64'
        Write-Host '(not the Microsoft Store version), do not open it, then connect the iPhone and run this again.'
        exit 1
    }
    $phones = @(& $tool usbmux list | Out-String | ConvertFrom-Json)
    if (-not $phones.Count) {
        Write-Host 'No iPhone found: connect it by USB, unlock it and answer "Trust".'
        exit 1
    }
    return $phones
}

$command = if ($args.Count) { $args[0] } else { '--help' }
if ($command -eq 'setup') {
    if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'setup needs an administrator: open PowerShell with "Run as administrator".'
    }
    Install-Wsl
    Install-Distro
    # python3 comes with Ubuntu's image; everything else is installed by these.
    Send-App
    Invoke-App root @('isolate')
    & $wsl --terminate $distro | Out-Null
    Invoke-App root @('packages')
    foreach ($step in 'swift', 'toolchain') { Invoke-App $user @($step) }
    Invoke-App $user @('doctor')
    exit 0
}
if ($command -eq 'phone') {
    foreach ($phone in Get-Phones (Get-PhoneTool)) { "{0}, iOS {1}, {2}" -f $phone.DeviceName, $phone.ProductVersion, $phone.Identifier }
    exit 0
}
if ($command -eq 'install') {
    if ($args.Count -gt 1) { $ipa = $args[1] } else {
        $ipa = Get-ChildItem (Join-Path $here 'out') -Filter '*-signed.ipa' -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
    }
    if (-not $ipa -or -not (Test-Path -LiteralPath $ipa)) { Write-Host 'No signed .ipa: run build and sign first.'; exit 1 }
    $tool = Get-PhoneTool
    Get-Phones $tool | Out-Null
    & $tool apps install (Resolve-Path -LiteralPath $ipa).ProviderPath
    exit $LASTEXITCODE
}
if (-not (Test-Distro)) { throw 'The distribution is not installed: run "bazelik.cmd setup".' }
if ($command -eq 'shell') {
    $folder = "/home/$user/src"
    if ($args.Count -gt 1) { $folder += '/' + $args[1] }
    & $wsl -d $distro -u $user --cd / --exec mkdir -p $folder
    & $wsl -d $distro -u $user --cd $folder
    exit $LASTEXITCODE
}
Send-App
if ($command -in 'isolate', 'packages') { $as = 'root' } else { $as = $user }
$arguments = [string[]]$args
$sent = $null
if ($command -eq 'renew' -and $arguments -notcontains '--udid' -and (Test-AppleService)) {
    # A free team's profile lists only registered devices: register the connected one.
    $phone = @(& (Get-PhoneTool) usbmux list | Out-String | ConvertFrom-Json) | Select-Object -First 1
    if ($phone) { $arguments += '--udid', $phone.Identifier }
}
if ($command -in 'identity', 'profile', 'sdk' -and $arguments.Count -gt 1) {
    $sent = Send-File $arguments[1]
    $arguments[1] = $sent
}
try {
    & $wsl -d $distro -u $as --cd "/home/$user" --exec python3 -W ignore -B "$app/bazelik.py" @arguments
    $code = $LASTEXITCODE
} finally {
    if ($sent) { & $wsl -d $distro -u $user --cd / --exec rm -f $sent }
}
if ($code -ne 0) { exit $code }
if ($command -eq 'isolate') { & $wsl --terminate $distro | Out-Null }
$marker = @{ build = 'built'; sign = 'signed' }[$command]
if ($marker) {
    # Absent when the command made nothing to fetch, as "build --analyze" does.
    $made = & $wsl -d $distro -u $user --cd / --exec bash -c "f=/home/$user/out/.new-$marker; test -f `$f && cat `$f && rm `$f"
    if ($made) { Receive-File $made }
}
exit 0
