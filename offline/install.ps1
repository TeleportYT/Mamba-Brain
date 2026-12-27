<#
.SYNOPSIS
  Install or upgrade Mamba Brain on a Windows host with Docker Desktop (the air-gapped host).

.DESCRIPTION
  The Windows twin of install.sh. Run it in an elevated PowerShell, inside the unpacked bundle folder:

    powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Dir C:\mamba-brain] [-Force] [-Sim] [-WithLlm]

  Verifies checksums, loads the images, unpacks source + models, runs the preflight (inside the backend image,
  with the same DNS settings as the stack, so it sees what Mamba will see), starts the stack with no build and no
  pulls, then runs the self-check and the contract test. First run: it creates .env and stops so you can fill it in.
  Upgrades keep .env, tls\, imports\, llm-auth\, the data volumes and OpenBao.

  Do not run install.sh through WSL on a folder under /mnt/c: it works but is very slow (handoff F10).
#>
[CmdletBinding()]
param(
  [string]$Dir = "C:\mamba-brain",
  [switch]$Force,
  [switch]$Sim,
  [switch]$WithLlm
)
# Continue, not Stop: Windows PowerShell 5.1 turns any stderr line of a native command into a terminating error.
# Every docker call checks $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
$Bundle = $PSScriptRoot
$Files = @("-f", "docker-compose.yml")
if ($WithLlm) { $Files += @("-f", "docker-compose.llm.yml") }
if ($Sim) { $Files += @("-f", "docker-compose.sim.yml") }

function Step($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Note($m) { Write-Host "   $m" }
function Die($m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }
function Compose { & docker compose @Files @args; if ($LASTEXITCODE -ne 0) { throw "docker compose $args failed" } }
function ComposeQuiet { & docker compose @Files @args 2>$null }

Step "checking Docker Desktop"
& docker version --format "{{.Server.Version}}" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { Die "Docker is not running. Start Docker Desktop (and turn on 'Start Docker Desktop when you sign in')." }
& docker compose version --short 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { Die "docker compose v2 is missing (it ships with Docker Desktop)." }
$osType = (& docker info --format "{{.OSType}}").Trim()
if ($osType -ne "linux") { Die "Docker Desktop is in Windows-containers mode. Switch to Linux containers (tray icon)." }

Step "verifying bundle checksums"
$bad = 0
Get-Content (Join-Path $Bundle "SHA256SUMS") | ForEach-Object {
  if ($_ -match '^([0-9a-f]{64})\s+\*?(.+)$') {
    $want = $Matches[1]; $rel = $Matches[2] -replace '^\./', ''
    $path = Join-Path $Bundle $rel
    if (-not (Test-Path -LiteralPath $path)) { Write-Host "   missing: $rel"; $bad++ }
    elseif ((Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLower() -ne $want) { Write-Host "   CHANGED: $rel"; $bad++ }
  }
}
if ($bad) { Die "$bad file(s) missing or corrupted. Re-copy those parts of the bundle." }

Step "checking architecture"
$want = "linux/amd64"
$pf = Join-Path $Bundle "images/PLATFORM.txt"
if (Test-Path $pf) { $want = (Get-Content $pf -Raw).Trim() }
$arch = (& docker info --format "{{.Architecture}}").Trim()
$hostPlat = if ($arch -in @("x86_64", "amd64")) { "linux/amd64" } elseif ($arch -in @("aarch64", "arm64")) { "linux/arm64" } else { "linux/$arch" }
if ($hostPlat -ne $want) { Die "bundle is for $want but Docker runs $hostPlat." }

Step "loading images (15-30 minutes for ~4 GB is normal)"
& docker load -i (Join-Path $Bundle "images/mamba-images.tar.gz")
if ($LASTEXITCODE -ne 0) { Die "docker load failed" }
foreach ($img in Get-Content (Join-Path $Bundle "images/IMAGES.txt")) {
  if (-not $img.Trim()) { continue }
  $got = (& docker image inspect --format "{{.Os}}/{{.Architecture}}" $img 2>$null)
  if ($got -ne $want) { Die "$img is '$got' after load (expected $want)" }
}
$Version = ((Get-Content (Join-Path $Bundle "images/IMAGES.txt")) | Where-Object { $_ -like "mamba-brain/backend:*" } |
  Select-Object -First 1) -replace '^mamba-brain/backend:', ''
$Backend = "mamba-brain/backend:$Version"

Step "installing to $Dir"
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
& tar -xzf (Join-Path $Bundle "mamba-brain-src.tar.gz") -C $Dir --strip-components=1
if ($LASTEXITCODE -ne 0) { Die "unpacking the source failed" }
foreach ($d in "models", "imports", "llm-auth", "backups") { New-Item -ItemType Directory -Force -Path (Join-Path $Dir $d) | Out-Null }
# models: copy what is missing (bge-m3 is large and never changes between releases)
$srcModels = Join-Path $Bundle "models"
if (Test-Path $srcModels) {
  Get-ChildItem -Path $srcModels -Recurse -File | ForEach-Object {
    $dest = Join-Path (Join-Path $Dir "models") $_.FullName.Substring($srcModels.Length).TrimStart('\', '/')
    if (-not (Test-Path -LiteralPath $dest)) {
      New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
      Copy-Item -LiteralPath $_.FullName -Destination $dest
    }
  }
  # Docling's models follow the Docling version in this release's image: refresh them
  if (Test-Path (Join-Path $srcModels "docling")) {
    Copy-Item -Recurse -Force (Join-Path $srcModels "docling/*") (Join-Path $Dir "models/docling")
  }
}
# The knowledge pack is replaced as a whole, so pages removed from it disappear from the index too
$pack = Join-Path $Bundle "knowledge-pack"
if (Test-Path $pack) {
  $destPack = Join-Path $Dir "knowledge-pack"
  if (Test-Path $destPack) { Remove-Item -Recurse -Force -LiteralPath $destPack }
  Copy-Item -Recurse $pack $destPack
}
Set-Location $Dir

function Set-EnvLine($key, $value) {
  $lines = @(); if (Test-Path .env) { $lines = @(Get-Content .env) }
  $found = $false
  $lines = $lines | ForEach-Object { if ($_ -match "^$key=") { $found = $true; "$key=$value" } else { $_ } }
  if (-not $found) { $lines += "$key=$value" }
  # LF line endings and no BOM, like the file compose and the preflight expect
  [IO.File]::WriteAllText((Join-Path $Dir ".env"), (($lines -join "`n") + "`n"))
}
function Get-EnvLine($key) {
  if (-not (Test-Path .env)) { return "" }
  $l = Get-Content .env | Where-Object { $_ -match "^$key=" } | Select-Object -Last 1
  if (-not $l) { return "" }
  return (($l -replace "^$key=", '') -replace '\s+#.*$', '').Trim().Trim('"')
}

if (-not (Test-Path "tls/server.crt") -or -not (Test-Path "tls/ca.pem")) {
  Note "no TLS material in $Dir\tls: generating LAB certs (replace with your internal CA's, see tls/README.md)"
  $h = Get-EnvLine "MAMBA_HOSTNAME"; if (-not $h) { $h = "mamba.lab" }
  & docker run --rm --user 0 -v "${Dir}:/mamba" --entrypoint bash $Backend /mamba/offline/make-lab-certs.sh $h
  if ($LASTEXITCODE -ne 0) { Die "making lab certificates failed" }
}
if (-not (Test-Path .env)) {
  $example = (Get-Content .env.example -Raw) -replace "`r`n", "`n"
  [IO.File]::WriteAllText((Join-Path $Dir ".env"), $example)
  Set-EnvLine "MAMBA_VERSION" $Version
  Write-Host ""
  Note "Created $Dir\.env from .env.example. Fill in the hostnames (APIC and Avi sites, the AI API, LDAP, the share),"
  Note "put your internal CA chain in $Dir\tls\ca.pem, then run .\install.ps1 again."
  Note "Tip: if servers are known by a bare name (no dots), set MAMBA_DNS_SEARCH=<your DNS domain> and MAMBA_DNS_NDOTS=2."
  exit 0
}
# Notepad may have saved .env with CRLF or a BOM; compose and the preflight read LF
$raw = [IO.File]::ReadAllText((Join-Path $Dir ".env"))
$clean = ($raw -replace "`r`n", "`n").TrimStart([char]0xFEFF)
if ($clean -ne $raw) { [IO.File]::WriteAllText((Join-Path $Dir ".env"), $clean); Note "normalised .env line endings" }
Set-EnvLine "MAMBA_VERSION" $Version
Note "release $Version"

Step "preflight (from inside Docker, with the stack's DNS settings; nothing is changed)"
$upgrade = [bool](ComposeQuiet ps -q proxy)
$pfArgs = @("--env", "/mamba/.env", "--ca", "/mamba/tls/ca.pem", "--in-container")
if ($upgrade) {
  Note "existing install found: upgrading (data, .env and tls\ are kept)"
  $pfArgs += "--upgrade"
  $sites = ComposeQuiet exec -T backend python -m app.sites
  if ($sites) { [IO.File]::WriteAllText((Join-Path $Dir "backups/.sites.tsv"), (($sites -join "`n") + "`n")); $pfArgs += @("--sites-file", "/mamba/backups/.sites.tsv") }
}
$ports = @((Get-EnvLine "MAMBA_HTTPS_PORT"), (Get-EnvLine "MAMBA_HTTP_PORT"))
if (-not $ports[0]) { $ports[0] = "443" }; if (-not $ports[1]) { $ports[1] = "80" }
$portFail = 0
foreach ($p in $ports) {
  $busy = $null
  if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
    $busy = Get-NetTCPConnection -State Listen -LocalPort ([int]$p) -ErrorAction SilentlyContinue
  }
  if ($busy -and -not $upgrade) { Write-Host ("  FAIL port:{0,-11} already in use (process {1})" -f $p, ($busy | Select-Object -First 1).OwningProcess); $portFail++ }
  else { Write-Host ("  PASS port:{0,-11} {1}" -f $p, $(if ($busy) { "in use by the running Mamba (upgrade)" } else { "free" })) }
}
$dnsArgs = @()
$search = Get-EnvLine "MAMBA_DNS_SEARCH"; if ($search) { $dnsArgs += @("--dns-search", $search) }
$ndots = Get-EnvLine "MAMBA_DNS_NDOTS"; if ($ndots) { $dnsArgs += @("--dns-option", "ndots:$ndots") }
& docker run --rm --user 0 @dnsArgs -v "${Dir}:/mamba" --entrypoint bash $Backend /mamba/offline/preflight.sh @pfArgs
$pfOk = ($LASTEXITCODE -eq 0) -and ($portFail -eq 0)
Remove-Item -ErrorAction SilentlyContinue (Join-Path $Dir "backups/.sites.tsv")
if (-not $pfOk) {
  if (-not $Force) { Die "Preflight found problems (above). Fix them, or re-run with -Force to install anyway." }
  Note "-Force: continuing despite preflight failures"
}

Step "starting (no build, no pulls)"
Compose up -d --no-build --pull never
Step "waiting for backend health"
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
  ComposeQuiet exec -T backend python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" | Out-Null
  if ($LASTEXITCODE -eq 0) { $healthy = $true; break }
  Start-Sleep -Seconds 5
}
if (-not $healthy) { Write-Host "   WARNING: backend is not healthy after 5 minutes: docker compose logs backend" -ForegroundColor Yellow }

Step "self-check"
ComposeQuiet exec -T backend python -m app.selfcheck --json /tmp/selfcheck.json
ComposeQuiet cp backend:/tmp/selfcheck.json ./selfcheck.json | Out-Null
Step "contract test (real APIC/Avi/Grafana/AI API vs what Mamba expects; counts and timings only)"
ComposeQuiet exec -T backend python -m app.contract --json /tmp/contract.json
ComposeQuiet cp backend:/tmp/contract.json ./contract.json | Out-Null
Write-Host ""
Write-Host "Done. UI: https://<MAMBA_HOSTNAME>/   Reports: $Dir\selfcheck.json, $Dir\contract.json"
Write-Host "Next: load the read-only credentials with offline\bao-put.ps1 (docs/ONPREM-INSTALL.md), then check the Health page."
Write-Host "Then check the whole system (safe to share: pass/fail, counts and timings; docs/SYSTEM-CHECK.md):"
Write-Host "  docker compose exec backend python -m app.syscheck --ldap-user 'CORP\you'"
