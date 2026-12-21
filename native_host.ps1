$stdin = [Console]::OpenStandardInput()
$lenBytes = New-Object byte[] 4
$read = $stdin.Read($lenBytes, 0, 4)
if ($read -eq 4) {
    $len = [BitConverter]::ToInt32($lenBytes, 0)
    if ($len -gt 0 -and $len -lt 1048576) {
        $buf = New-Object byte[] $len
        [void]$stdin.Read($buf, 0, $len)
    }
}

$wsl = if ([Environment]::Is64BitProcess) { "$env:SystemRoot\System32\wsl.exe" } else { "$env:SystemRoot\Sysnative\wsl.exe" }
$wslArgs = "--cd /mnt/c/Users/GUILA/Documents/youtube_downloader /home/guilluxnow/.venv-yt/bin/python video_downloader.py"

try {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -Namespace root/cimv2 -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "`"$wsl`" $wslArgs"
        ProcessStartupInformation = $startup
    }
    if ($res.ReturnValue -ne 0) {
        throw "WMI ReturnValue $($res.ReturnValue)"
    }
} catch {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $wsl
    $psi.Arguments = $wslArgs
    $psi.CreateNoWindow = $true
    $psi.UseShellExecute = $false
    $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    [void][System.Diagnostics.Process]::Start($psi)
}

$resp = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
$stdout = [Console]::OpenStandardOutput()
$stdout.Write([BitConverter]::GetBytes([int]$resp.Length), 0, 4)
$stdout.Write($resp, 0, $resp.Length)
$stdout.Flush()