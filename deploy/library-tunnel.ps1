# Start from the user's Startup folder with a known SSH host alias.
param([Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$SshAlias)

$mutex = New-Object System.Threading.Mutex($false, 'Local\LyricaLibraryTunnel')
if (-not $mutex.WaitOne(0)) { $mutex.Dispose(); exit }
try {
    $ssh = (Get-Command ssh.exe -CommandType Application -ErrorAction Stop).Source
    $tunnelArgs = @(
        '-N', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=8',
        '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
        '-L', '127.0.0.1:43830:127.0.0.1:43830', $SshAlias
    )
    while ($true) {
        & $ssh @tunnelArgs
        Start-Sleep -Seconds 5
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
