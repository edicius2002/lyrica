# First-time setup beside a portable Lyrica.exe. Never replace existing settings.
param(
    [Parameter(Mandatory=$true)][string]$LibraryUrl,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{32}$')][string]$LibraryId
)
$ErrorActionPreference = 'Stop'
if ($LibraryUrl -cnotmatch '^https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net(:43831|:443)?$') {
    throw 'Use the exact private HTTPS origin of the Pi.'
}
$settings = Join-Path $PSScriptRoot '.env'
if (Test-Path -LiteralPath $settings) { throw 'Existing .env found. Use the migration guide.' }
if (!(Test-Path -LiteralPath (Join-Path $PSScriptRoot 'Lyrica.exe'))) {
    throw 'Place this script beside Lyrica.exe.'
}
$root = if ($env:LYRICA_CACHE_DIR) { $env:LYRICA_CACHE_DIR } else {
    Join-Path $env:LOCALAPPDATA 'Lyrica'
}
if (Get-ChildItem -LiteralPath (Join-Path $root 'library') -Filter '*.sqlite' -ErrorAction SilentlyContinue) {
    throw 'Existing cache found. Link the original cache before changing the library URL.'
}
Add-Type -AssemblyName System.Net.Http
$handler = New-Object System.Net.Http.HttpClientHandler
$handler.AllowAutoRedirect = $false
$handler.UseProxy = $false
$client = New-Object System.Net.Http.HttpClient($handler)
$client.Timeout = [TimeSpan]::FromSeconds(12)
$secret = Read-Host "Lyrica token for $LibraryUrl" -AsSecureString
try {
    $token = [System.Net.NetworkCredential]::new('', $secret).Password
    if ($token -cnotmatch '^[!-~]+$') { throw 'Invalid token format.' }
    $client.DefaultRequestHeaders.Add('Authorization', "Bearer $token")
    $client.DefaultRequestHeaders.Add('X-Lyrica-Library', $LibraryId)
    $response = $client.GetAsync("$LibraryUrl/v1/info").GetAwaiter().GetResult()
    if ([int]$response.StatusCode -ne 200) { throw 'Library authentication failed.' }
    $info = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
    if ($info.library_id -cne $LibraryId -or $info.protocol -ne 1) {
        throw 'The library identity or protocol does not match.'
    }
    $content = @(
        "LYRICA_LIBRARY_URL=$LibraryUrl"
        "LYRICA_LIBRARY_ID=$LibraryId"
        "LYRICA_LIBRARY_TOKEN=$token"
        'LYRICA_LIBRARY_CACHE_MB=512'
        'LYRICA_BROWSER_SOURCE=1'
    ) -join [Environment]::NewLine
    $file = [IO.File]::Open($settings, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($content)
        $file.Write($bytes, 0, $bytes.Length)
    } finally {
        $file.Dispose()
    }
    Write-Output 'Library verified. Open Lyrica.exe.'
} finally {
    $client.Dispose()
    $secret.Dispose()
    $content = $bytes = $token = $null
}
