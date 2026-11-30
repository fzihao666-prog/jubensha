param([switch]$CheckModel, [int]$Port = 8765, [string]$Lan)

$ErrorActionPreference = 'Stop'
$credentialPath = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Codex/WellPlay/deepseek.dpapi'
if (-not (Test-Path -LiteralPath $credentialPath)) { throw '未找到 DeepSeek 密钥。' }
$secureKey = Get-Content -LiteralPath $credentialPath -Raw | ConvertTo-SecureString
$clearKey = [System.Net.NetworkCredential]::new('', $secureKey).Password
$url = 'https://api.deepseek.com/chat/completions'
$model = 'deepseek-flash'

if ($CheckModel) {
    $body = @{
        model = $model
        thinking = @{type = 'disabled'}
        max_tokens = 12
        messages = @(@{role = 'user'; content = 'Reply only: OK'})
    } | ConvertTo-Json -Depth 5 -Compress
    try {
        $response = Invoke-RestMethod -Uri $url -Method Post -ContentType 'application/json' `
            -Headers @{Authorization = "Bearer $clearKey"} -Body $body -TimeoutSec 25
        if (-not $response.choices[0].message.content) { throw 'Empty response' }
        "DeepSeek connected: $($response.model)"
    } catch {
        if ($_.Exception.Response) {
            throw "DeepSeek HTTP $([int]$_.Exception.Response.StatusCode)"
        }
        throw 'DeepSeek connection did not return a usable response.'
    }
    return
}

$settings = @{
    WELLPLAY_DM_URL = $url
    WELLPLAY_DM_MODEL = $model
    WELLPLAY_DM_KEY = $clearKey
    WELLPLAY_PLAYER_URL = $url
    WELLPLAY_PLAYER_MODEL = $model
    WELLPLAY_PLAYER_KEY = $clearKey
}
$previous = @{}
foreach ($name in $settings.Keys) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
}
try {
    $webArgs = @('-X', 'utf8', '-B', (Join-Path $PSScriptRoot 'hosted_web.py'), '--port', $Port)
    if ($Lan) { $webArgs += @('--lan', $Lan) }
    python @webArgs
    if ($LASTEXITCODE -ne 0) { throw "WellPlay exited with code $LASTEXITCODE" }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
