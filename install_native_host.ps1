$baseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$batPath = Join-Path $baseDir "native_host.bat"

Write-Host "Ouvrez chrome://extensions, copiez l'ID de 'Video Downloader Bridge' (ex: abcdef...)"
$chromeId = Read-Host "ID de l'extension Chrome/Edge (laissez vide si vous n'utilisez que Firefox)"

if (-not [string]::IsNullOrWhiteSpace($chromeId)) {
    $chromeId = $chromeId.Trim()
    $chromeManifest = @{
        name = "com.videodownloader.bridge"
        description = "Lance Video Downloader depuis Chrome/Edge"
        path = $batPath
        type = "stdio"
        allowed_origins = @("chrome-extension://$chromeId/")
    } | ConvertTo-Json

    $chromeJsonPath = Join-Path $baseDir "com.videodownloader.bridge.chrome.json"
    [System.IO.File]::WriteAllText($chromeJsonPath, $chromeManifest, [System.Text.UTF8Encoding]::new($false))

    New-Item -Path "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.videodownloader.bridge" -Force | Out-Null
    Set-ItemProperty -Path "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.videodownloader.bridge" -Name "(Default)" -Value $chromeJsonPath

    New-Item -Path "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.videodownloader.bridge" -Force | Out-Null
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.videodownloader.bridge" -Name "(Default)" -Value $chromeJsonPath
    Write-Host "OK : Enregistre pour Chrome et Edge."
}

$ffManifest = @{
    name = "com.videodownloader.bridge"
    description = "Lance Video Downloader depuis Firefox"
    path = $batPath
    type = "stdio"
    allowed_extensions = @("video-downloader-bridge@local.dev")
} | ConvertTo-Json

$ffJsonPath = Join-Path $baseDir "com.videodownloader.bridge.firefox.json"
[System.IO.File]::WriteAllText($ffJsonPath, $ffManifest, [System.Text.UTF8Encoding]::new($false))

New-Item -Path "HKCU:\Software\Mozilla\NativeMessagingHosts\com.videodownloader.bridge" -Force | Out-Null
Set-ItemProperty -Path "HKCU:\Software\Mozilla\NativeMessagingHosts\com.videodownloader.bridge" -Name "(Default)" -Value $ffJsonPath
Write-Host "OK : Enregistre pour Firefox."