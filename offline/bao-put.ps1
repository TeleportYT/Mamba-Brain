<#
.SYNOPSIS
  Load one read-only service-account credential into OpenBao, from a Windows Mamba host (twin of bao-put.sh).

.DESCRIPTION
  Run in the install folder (e.g. C:\mamba-brain):

    .\offline\bao-put.ps1 <name> key=value key=@file key=- ...

    .\offline\bao-put.ps1 apic      username=mamba-ro cert_name=mamba private_key_pem=@C:\keys\mamba-ro.key
    .\offline\bao-put.ps1 apic/DC2  username=mamba-ro cert_name=mamba private_key_pem=@C:\keys\mamba-ro-dc2.key
    .\offline\bao-put.ps1 avi       username=mamba-ro password=-
    .\offline\bao-put.ps1 grafana   token=-                    (or: username=mamba-ro password=-)
    .\offline\bao-put.ps1 llm       api_key=-

  key=-      asks for the value (hidden, not in history). Use it for every password and token.
  key=@file  reads the value from a file (e.g. a PEM private key). An empty file is refused.
  Writes secret/mamba/<name> and REPLACES what was there (give every key of that secret each time).
  Uses a 10-minute token with the mamba-admin-seed policy, minted from the root token openbao-init keeps in its
  private volume, and revokes it when done. Values are never printed.
#>
param([Parameter(Mandatory = $true, Position = 0)][string]$Name,
      [Parameter(ValueFromRemainingArguments = $true)][string[]]$Pairs)
$ErrorActionPreference = "Continue"   # see install.ps1: native stderr must not abort Windows PowerShell 5.1
Set-Location (Split-Path $PSScriptRoot -Parent)
function Die($m) { Write-Host $m -ForegroundColor Red; exit 2 }

$Name = $Name -replace '^secret/', '' -replace '^mamba/', ''
if ($Name -notmatch '^[A-Za-z0-9_./-]+$') { Die "bad secret name: $Name" }
if (-not $Pairs) { Die "give at least one key=value, key=@file or key=-" }

$data = [ordered]@{}
foreach ($kv in $Pairs) {
  $i = $kv.IndexOf("=")
  if ($i -lt 1) { Die "expected key=value, key=@file or key=-: $kv" }
  $k = $kv.Substring(0, $i); $v = $kv.Substring($i + 1)
  if ($v -eq "-") {
    $sec = Read-Host -AsSecureString "  $Name $k"
    $v = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
    if (-not $v) { Die "empty value for $k" }
  } elseif (-not $v) {
    Die "empty value for $k (use $k=- to type it)"
  } elseif ($v.StartsWith("@")) {
    $f = $v.Substring(1)
    if (-not (Test-Path -LiteralPath $f)) { Die "cannot read $f" }
    $v = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $f)) -replace "`r`n", "`n"
    if (-not $v.Trim()) { Die "$f is empty: refusing to store an empty $k" }
  }
  $data[$k] = $v
}
$json = $data | ConvertTo-Json -Compress

if (-not (& docker compose ps --status running -q openbao 2>$null)) { Die "openbao is not running: start the stack first (.\install.ps1)" }
$root = (& docker compose run --rm --no-deps -T --entrypoint sh openbao-init -c "awk -F': ' '/Initial Root Token/ {print `$2}' /keys/init.txt" 2>$null | Out-String).Trim()
if (-not $root) { Die "no root token in the bao-keys volume (moved to Shamir/auto-unseal? then use your own admin token)" }
$seed = (& docker compose exec -T -e "BAO_TOKEN=$root" openbao bao token create -policy=mamba-admin-seed -ttl=10m -field=token | Out-String).Trim()
Remove-Variable root
if (-not $seed) { Die "could not mint a short-lived token from OpenBao" }
try {
  $json | & docker compose exec -T -e "BAO_TOKEN=$seed" openbao bao kv put "secret/mamba/$Name" - | Out-Null
  if ($LASTEXITCODE -ne 0) { Die "writing secret/mamba/$Name failed" }
  Write-Host "stored secret/mamba/$Name (keys: $($data.Keys -join ' '))"
  Write-Host "check it: docker compose exec backend python -m app.selfcheck   (or the Health page)"
} finally {
  & docker compose exec -T -e "BAO_TOKEN=$seed" openbao bao token revoke -self 2>$null | Out-Null
}
