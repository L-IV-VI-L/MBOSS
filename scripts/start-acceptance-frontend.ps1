# 为本机 5174 生成固定前端，开发时编辑源码不会触发验收浏览器重新加载。
param([string]$NodeExe = 'node')
$ErrorActionPreference = 'Stop'
$repoPath = Split-Path -Parent $PSScriptRoot
$frontendPath = Join-Path $repoPath 'frontend'
$vitePath = (Resolve-Path -LiteralPath (Join-Path $frontendPath 'node_modules/vite/bin/vite.js')).Path
$nodePath = (Get-Command $NodeExe -CommandType Application).Source
$cachePath = Join-Path $repoPath '.cache/acceptance-frontend'
$releasePath = Join-Path $cachePath ([guid]::NewGuid().ToString('N'))
$health = 'http://127.0.0.1:8000/api/infra/health/'
if ((Invoke-WebRequest -UseBasicParsing $health -TimeoutSec 5).StatusCode -ne 200) { throw '请先启动本机 8000 开发后端。' }
[void][IO.Directory]::CreateDirectory($releasePath)
Push-Location $frontendPath
try {
    & $nodePath 'node_modules/vue-tsc/bin/vue-tsc.js' --noEmit
    if ($LASTEXITCODE -ne 0) { throw '前端类型检查失败。' }
    & $nodePath $vitePath build --outDir $releasePath
    if ($LASTEXITCODE -ne 0) { throw '前端构建失败。' }
} finally { Pop-Location }
$entry = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $releasePath 'index.html')
if ($entry -match '/@vite/client' -or $entry -notmatch 'src="(/assets/[^"]+\.js)"') {throw '构建缺少固定的入口脚本。'}
$asset = $Matches[1]
$expected = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $releasePath $asset.TrimStart('/'))).Hash
# 先完整构建，再接管本工作树的 Vite 监听。端口若另有用途则保留原服务。
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object LocalPort -eq 5174)
if ($listeners.Count -gt 1) {throw '5174 存在多个监听地址，请核对。'}
$baseArgs = @('--host','127.0.0.1','--port','5174','--strictPort')
$priorArgs = $null
if ($listeners.Count -eq 1) {
    $ownerProc = Get-CimInstance Win32_Process -Filter ('ProcessId='+$listeners[0].OwningProcess)
    $line = $ownerProc.CommandLine.Replace('/','\')
    if ($ownerProc.Name -ne 'node.exe' -or !$line.Contains($vitePath.Replace('/','\')) -or $line -notmatch '--port\s+5174\b' -or $listeners[0].LocalAddress -ne '127.0.0.1') {throw '5174 当前不属于此工作树的本机 Vite。'}
    $priorArgs = $baseArgs
    if ($line -match '\s+preview\s+') {
        if ($line -notmatch '--outDir\s+"?([^"]+?)(?:"|\s+--|$)') {throw '无法核实原固定版本。'}
        $priorPath = [IO.Path]::GetFullPath($Matches[1].Trim())
        if (!$priorPath.StartsWith([IO.Path]::GetFullPath($cachePath)+'\',[StringComparison]::OrdinalIgnoreCase) -or !(Test-Path -LiteralPath (Join-Path $priorPath 'index.html'))) {throw '原固定版本不在本工作树的验收目录。'}
        $priorArgs = @('preview','--outDir',('"'+$priorPath+'"')) + $baseArgs
    }
    Stop-Process -Id $ownerProc.ProcessId -ErrorAction Stop
    $null = Wait-Process -Id $ownerProc.ProcessId -Timeout 8 -ErrorAction SilentlyContinue
}
function Start-Frontend([string[]]$viteArgs) {
    Start-Process -FilePath $nodePath -ArgumentList (@(('"'+$vitePath+'"'))+$viteArgs) -WorkingDirectory $frontendPath -WindowStyle Hidden -PassThru
}
try {
    $started = Start-Frontend (@('preview','--outDir',('"'+$releasePath+'"'))+$baseArgs)
    $client = New-Object System.Net.WebClient
    $client.Proxy = $null
    try {
        foreach ($attempt in 1..30) {
            if ($started.HasExited) {throw '5174 预览进程提前退出。'}
            try {$html = $client.DownloadString('http://127.0.0.1:5174/')} catch {$html = ''}
            if ($html.Contains($asset)) {break}
            Start-Sleep -Milliseconds 300
        }
        if (!$html.Contains($asset) -or $html.Contains('/@vite/client')) {throw '页面未加载本次固定构建。'}
        $bytes = $client.DownloadData('http://127.0.0.1:5174'+$asset)
        $sha = [Security.Cryptography.SHA256]::Create()
        try {$served = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-','')} finally {$sha.Dispose()}
        if ($served -ne $expected) {throw '5174 入口脚本与本次构建不符。'}
        $null = $client.DownloadString('http://127.0.0.1:5174/api/infra/health/')
    } finally {$client.Dispose()}
} catch {
    if ($started -and !$started.HasExited) {Stop-Process -Id $started.Id; $started.WaitForExit(8000) | Out-Null}
    if ($null -ne $priorArgs) {$null = Start-Frontend $priorArgs}
    throw
}
Write-Output ('5174 已验证固定构建 '+$asset+' SHA256 '+$expected)
