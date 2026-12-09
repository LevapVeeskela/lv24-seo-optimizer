#Requires -Version 7.0
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'Only disposable hosted Windows CI is allowed.'
}
$workspace = (Get-Location).Path
$desktop = Join-Path $workspace 'desktop'
$wheel = Get-Item -LiteralPath 'dist/lv24_seo-0.18.0-py3-none-any.whl'
$report = Get-Content 'qualified-release/qualification.json' -Raw | ConvertFrom-Json -AsHashtable
if ($report.source_commit -ne $env:BACKEND_SHA -or $report.version -ne '0.18.0' -or $report.published -ne $false) { throw 'Qualification provenance mismatch.' }
$entry = $report.artifacts[$wheel.Name]
$digest = (Get-FileHash -LiteralPath $wheel.FullName).Hash.ToLowerInvariant()
if ($digest -ne $entry.sha256 -or $wheel.Length -ne $entry.size) { throw 'Wheel digest or size mismatch.' }
$evidence = Join-Path $workspace 'evidence'
New-Item -ItemType Directory -Force $evidence | Out-Null
Copy-Item 'qualified-release/qualification.json' $evidence
Set-Location $desktop
if ((git rev-parse HEAD).Trim() -ne $env:DESKTOP_SHA) { throw 'Desktop commit mismatch.' }
$root = Join-Path $env:RUNNER_TEMP ("lv24-exact-wheel-" + [guid]::NewGuid().ToString('N'))
$sidecar = Join-Path $root 'sidecar'
New-Item -ItemType Directory -Path $root | Out-Null
Remove-Item Env:TAURI_SIGNING_PRIVATE_KEY,Env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD -ErrorAction SilentlyContinue
npm ci
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv python install 3.12
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --no-project --python 3.12 python scripts/build-sidecar.py --engine-version 0.18.0 --engine-wheel $wheel.FullName --wheel-sha256 $digest --target x86_64-pc-windows-msvc --out $sidecar
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$info = Get-Content "$sidecar/build-info.json" -Raw | ConvertFrom-Json
if (-not $info.qualificationOnly -or $info.engineWheelSha256 -ne $digest) { throw 'Sidecar metadata mismatch.' }
Copy-Item "$sidecar/build-info.json" $evidence
New-Item -ItemType Directory -Force src-tauri/engine | Out-Null
if (Test-Path src-tauri/engine/lv24-seo) { throw 'Engine path already exists.' }
Copy-Item "$sidecar/lv24-seo" src-tauri/engine/lv24-seo -Recurse
$config = Join-Path $root 'tauri.json'
'{"bundle":{"createUpdaterArtifacts":false}}' | Set-Content -LiteralPath $config -Encoding utf8
npm run tauri build -- --bundles nsis --config $config -- --locked
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
git diff --exit-code -- package-lock.json src-tauri/Cargo.lock src-tauri/tauri.conf.json
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$installers = @(Get-ChildItem src-tauri/target/release/bundle/nsis -Filter '*-setup.exe' -File)
if ($installers.Count -ne 1) { throw 'Expected exactly one installer.' }
$env:GITHUB_WORKSPACE = $desktop
try {
    ./scripts/test-windows-installer.ps1 -Candidate $installers[0].FullName -ExpectedEngine 0.18.0 -ExpectedVersion 0.10.0 -ExpectedEngineSha256 $info.sha256 -ExpectedEngineRoot src-tauri/engine/lv24-seo
} finally {
    if (Test-Path installer-lifecycle.json) { Copy-Item installer-lifecycle.json $evidence }
    $env:GITHUB_WORKSPACE = $workspace
}
