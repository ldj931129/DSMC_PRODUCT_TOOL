# DSMC PRODUCT TOOL 새 버전 배포: EXE 빌드 -> SHA256 -> 회사 GitHub 릴리스 생성
# 사용:  .\RELEASE.ps1            (update.json 의 저장소로)
#        .\RELEASE.ps1 -Repo m3sen/dsmc-product-tool-release
#        .\RELEASE.ps1 -NoBuild   (dist\DSMC_PRODUCT_TOOL.exe 이미 있으면 빌드 생략)
# 준비: GitHub CLI(gh) 설치 + gh auth login 한 번 (회사 GitHub Enterprise면 gh auth login --hostname 주소)
param([string]$Repo = "", [switch]$NoBuild)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$ver = [regex]::Match((Get-Content lite_core.py -Raw -Encoding UTF8), "APP_VERSION = '([\d.]+)'").Groups[1].Value
if (-not $ver) { throw "lite_core.py 에서 APP_VERSION 을 못 찾음" }
if (-not $Repo -and (Test-Path update.json)) { $Repo = (Get-Content update.json -Raw -Encoding UTF8 | ConvertFrom-Json).repo }
if (-not $Repo) { $Repo = [regex]::Match((Get-Content updater.py -Raw -Encoding UTF8), "DEFAULT_REPO = '([^']*)'").Groups[1].Value }
if (-not $Repo) { throw "저장소를 모름 -> update.json 에 repo 를 넣거나 .\RELEASE.ps1 -Repo owner/repo" }
if ($Repo -match '^https?://([^/]+)/([^/]+/[^/]+?)(\.git)?/?$') {
    if ($Matches[1] -ne 'github.com') { $env:GH_HOST = $Matches[1] }   # GitHub Enterprise
    $Repo = $Matches[2]
}
Write-Host "버전 $ver  ->  $Repo" -ForegroundColor Cyan

if (-not $NoBuild) {
    cmd /c "BUILD_EXE.cmd nopause"
    if ($LASTEXITCODE -ne 0) { throw "빌드 실패" }
}
$exe = Join-Path $PSScriptRoot "dist\DSMC_PRODUCT_TOOL.exe"
if (-not (Test-Path $exe)) { throw "$exe 없음" }
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
$shaFile = "$exe.sha256"
"$hash  DSMC_PRODUCT_TOOL.exe" | Set-Content -Encoding Ascii $shaFile

# 릴리스 설명 = README_KO.txt 의 [버전 변경] 부분
$readme = Get-Content README_KO.txt -Raw -Encoding UTF8
$m = [regex]::Match($readme, "(?s)\[" + [regex]::Escape($ver) + " 변경\].*?(?=\r?\n\[|\z)")
$notes = if ($m.Success) { $m.Value.Trim() } else { "DSMC PRODUCT TOOL $ver" }
$notesFile = Join-Path $PSScriptRoot "dist\notes_$ver.md"
[IO.File]::WriteAllText($notesFile, $notes + "`n`nsha256: $hash`n", (New-Object Text.UTF8Encoding $false))

gh release create "v$ver" $exe $shaFile --repo $Repo --title "DSMC PRODUCT TOOL $ver" --notes-file $notesFile
if ($LASTEXITCODE -ne 0) { throw "릴리스 실패 -> gh auth login 했는지, v$ver 태그가 이미 있는지 확인" }
Write-Host "완료: 라인 PC들은 다음 실행 때 [⬆ 새 버전 $ver] 을 보게 됩니다." -ForegroundColor Green
