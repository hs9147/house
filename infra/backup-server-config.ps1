<#
.SYNOPSIS
  운영 서버의 주요 설정 파일을 비밀값을 가려 사내 Gitea의 비공개 저장소에 백업한다.

.DESCRIPTION
  무엇을: IIS(applicationHost.config, 사이트·애플리케이션별 web.config), PaaS .env, Gitea app.ini, 서비스(nssm) 구성.
  어디로: -RepoDir의 git 작업 폴더 → origin(사내 Gitea 비공개 저장소). 바뀐 것이 있을 때만 커밋·푸시한다.
  비밀값: 키 이름이 비밀처럼 보이면(SECRET·TOKEN·PASSWORD·KEY·DSN·CONNECTION…) 값을 [masked:sha256 앞 8자리]로 바꾼다(XML 속성에도 들어가게 <>를 쓰지 않는다)
          — 값은 남기지 않고, 바뀌었는지만 알 수 있다. 가린 뒤에도 비밀 모양(개인키·토큰 접두사·평문 password=)이 남아
          있으면 커밋하지 않고 멈춘다.
  왜 GitHub가 아니라 사내 Gitea인가: 앱 저장소(GitHub)는 외부다. 서버 설정에는 내부 호스트·IP·규칙이 들어 있다.

  applicationHost.config를 읽으려면 **관리자 권한(UAC 승격) PowerShell**이 필요하다.

.EXAMPLE
  .\backup-server-config.ps1 -RepoDir C:\ops\gpax-server-config -PaasEnv D:\paas\.env -GiteaIni D:\gitea\custom\conf\app.ini -Services paas,gitea
.EXAMPLE
  .\backup-server-config.ps1 -RepoDir C:\ops\gpax-server-config -DryRun   # 무엇을 모으고 무엇을 가리는지만 보인다(커밋 없음)
#>
param(
  [Parameter(Mandatory = $true)][string]$RepoDir,
  [string]$PaasEnv = '',
  [string]$GiteaIni = '',
  [string[]]$Services = @(),
  [string]$IisConfig = "$env:windir\System32\inetsrv\config\applicationHost.config",
  [switch]$SkipIis,
  [switch]$DryRun,
  [switch]$NoPush
)
$ErrorActionPreference = 'Stop'

# 키 이름이 이 모양이면 값을 가린다(대소문자 무시).
$SecretKey = '(SECRET|TOKEN|PASSW|PWD|PRIVATE|CREDENTIAL|API_?KEY|ACCESS_?KEY|FERNET|DSN|DATABASE_URL|CONNECTION|COOKIE|SALT|CLIENTS|(^|_)KEY$|(^|_)AUTH($|_))'
# 가린 뒤에도 이것이 보이면 멈춘다. 대소문자를 구분해 본다(-cmatch) — 키 이름 PAAS_…가 토큰 접두사 paas_에 걸리지 않게.
$Leaks = @(
  '-----BEGIN [A-Z ]*PRIVATE KEY-----',
  '\bghp_[A-Za-z0-9]{20,}', '\bglpat-[A-Za-z0-9_-]{16,}', '\bsk-[A-Za-z0-9]{20,}', '\bAKIA[0-9A-Z]{16}\b',
  '\bpaas_[A-Za-z0-9_-]{16,}', '\bmcpr_[A-Za-z0-9_-]{16,}',
  '(?i)password\s*=\s*"(?!\[masked)[^"]+"', '(?i)\bpwd=(?!\[masked)[^;"\s]+'
)

function Get-Mask([string]$value) {
  if ([string]::IsNullOrEmpty($value)) { return $value }
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $hex = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($value)) | ForEach-Object { $_.ToString('x2') })
  return "[masked:$($hex.Substring(0, 8))]"
}

# KEY=VALUE(.env) · KEY = VALUE(ini) 한 줄씩
function Protect-KeyValue([string]$text) {
  $out = foreach ($line in ($text -split "`r?`n")) {
    if ($line -match '^\s*([#;]|$)') { $line; continue }
    if ($line -match '^(\s*(?:export\s+)?([A-Za-z0-9_.\-]+)\s*[=:]\s*)(.*)$') {
      $prefix, $key, $value = $Matches[1], $Matches[2], $Matches[3]
      if ($key -match $SecretKey -or $value -match '://[^/\s:@]+:[^/\s@]+@') { "$prefix$(Get-Mask $value.Trim())" } else { $line }
    } else { $line }
  }
  return ($out -join "`r`n")
}

# XML(web.config·applicationHost.config) — 비밀 속성과 <add key="비밀" value="…">
function Protect-Xml([string]$text) {
  $attr = '(?i)\b(password|connectionString|validationKey|decryptionKey|[A-Za-z]*Password|clientSecret|secret)\s*=\s*"([^"]*)"'
  $text = [regex]::Replace($text, $attr, { param($m) "$($m.Groups[1].Value)=`"$(Get-Mask $m.Groups[2].Value)`"" })
  $add = '(?i)(<add\b[^>]*\b(?:key|name)\s*=\s*"([^"]*)"[^>]*\bvalue\s*=\s*")([^"]*)(")'
  $text = [regex]::Replace($text, $add, {
      param($m)
      if ($m.Groups[2].Value -match $SecretKey) { "$($m.Groups[1].Value)$(Get-Mask $m.Groups[3].Value)$($m.Groups[4].Value)" } else { $m.Value }
    })
  return $text
}

$collected = New-Object System.Collections.Generic.List[object]
function Add-File([string]$source, [string]$target, [string]$kind) {
  if (-not (Test-Path -LiteralPath $source)) { Write-Warning "없음: $source"; return }
  $raw = Get-Content -LiteralPath $source -Raw -Encoding UTF8
  $safe = switch ($kind) { 'xml' { Protect-Xml $raw } 'kv' { Protect-KeyValue $raw } default { $raw } }
  $collected.Add([pscustomobject]@{ Source = $source; Target = $target; Text = $safe })
}

# --- IIS ---
if (-not $SkipIis) {
  Add-File $IisConfig 'iis/applicationHost.config' 'xml'
  Import-Module WebAdministration
  foreach ($site in Get-Website) {
    $root = [Environment]::ExpandEnvironmentVariables($site.physicalPath)
    Add-File (Join-Path $root 'web.config') "iis/sites/$($site.name)/web.config" 'xml'
    foreach ($app in Get-WebApplication -Site $site.name) {
      $p = [Environment]::ExpandEnvironmentVariables($app.PhysicalPath)
      Add-File (Join-Path $p 'web.config') "iis/sites/$($site.name)$($app.path)/web.config" 'xml'
    }
  }
}
# --- 앱 ---
if ($PaasEnv) { Add-File $PaasEnv 'paas/.env.masked' 'kv' }
if ($GiteaIni) { Add-File $GiteaIni 'gitea/app.ini.masked' 'kv' }
# --- 서비스(nssm) ---
foreach ($svc in $Services) {
  $dump = (& nssm dump $svc 2>$null) -join "`r`n"
  if (-not $dump) { Write-Warning "nssm dump 실패: $svc"; continue }
  # AppEnvironmentExtra 등에 KEY=VALUE가 실린다 — 같은 규칙으로 가린다
  $dump = [regex]::Replace($dump, '(?m)(\b[A-Za-z0-9_]+)=(\S+)', {
      param($m) if ($m.Groups[1].Value -match $SecretKey) { "$($m.Groups[1].Value)=$(Get-Mask $m.Groups[2].Value)" } else { $m.Value } })
  $collected.Add([pscustomobject]@{ Source = "nssm dump $svc"; Target = "services/$svc.nssm.txt"; Text = $dump })
}

# --- 비밀이 남았는지 ---
$leaked = foreach ($f in $collected) { foreach ($p in $Leaks) { if ($f.Text -cmatch $p) { "$($f.Target): /$p/" } } }
if ($leaked) {
  Write-Error ("가린 뒤에도 비밀 모양이 남았습니다 — 커밋하지 않습니다:`n  " + ($leaked -join "`n  "))
}

if ($DryRun) {
  $collected | ForEach-Object { '{0,-48} <- {1}' -f $_.Target, $_.Source }
  'DryRun: 커밋하지 않았습니다.'
  return
}

# --- 쓰기·커밋 ---
if (-not (Test-Path (Join-Path $RepoDir '.git'))) { throw "git 작업 폴더가 아닙니다: $RepoDir (사내 Gitea 저장소를 먼저 clone하세요)" }
$utf8 = New-Object System.Text.UTF8Encoding($false)
foreach ($f in $collected) {
  $dest = Join-Path $RepoDir $f.Target
  New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
  [IO.File]::WriteAllText($dest, $f.Text, $utf8)
}
# 시각은 커밋 메시지에만 — 여기 적으면 바뀐 것이 없어도 매번 커밋이 생긴다.
$manifest = @("# 서버 설정 백업", "", "- 서버: $env:COMPUTERNAME", "",
  "| 백업 | 원본 |", "|---|---|") + ($collected | ForEach-Object { "| ``$($_.Target)`` | ``$($_.Source)`` |" }) +
  @("", "비밀값은 [masked:sha256 앞 8자리]로 가렸다 — 복원할 때는 원래 값을 따로 넣는다.")
[IO.File]::WriteAllText((Join-Path $RepoDir 'MANIFEST.md'), ($manifest -join "`r`n"), $utf8)

Push-Location $RepoDir
try {
  git add -A
  if (-not (git status --porcelain)) { '바뀐 것이 없습니다.'; return }
  git commit -q -m "서버 설정 백업 $(Get-Date -Format 'yyyy-MM-dd HH:mm') ($env:COMPUTERNAME)"
  if (-not $NoPush) { git push -q origin HEAD }
  git log --oneline -1
} finally { Pop-Location }
