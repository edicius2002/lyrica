# Start from the user's Startup folder with a known SSH host alias.
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$SshAlias,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$TailscaleHost
)

$mutex = New-Object System.Threading.Mutex($false, 'Local\LyricaLibraryTunnel')
if (-not $mutex.WaitOne(0)) { $mutex.Dispose(); exit }
try {
    $ssh = (Get-Command ssh.exe -CommandType Application -ErrorAction Stop).Source
    $tunnelArgs = @(
        '-N', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=8',
        '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
        '-L', '127.0.0.1:43830:127.0.0.1:43830'
    )
    if ($TailscaleHost) {
        # Change only the address. Verify the same server key on both routes.
        $config = & $ssh -G $SshAlias
        $keyHost = ($config -match '^hostkeyalias ') -replace '^hostkeyalias ', ''
        if (-not $keyHost) {
            $keyHost = ($config -match '^hostname ') -replace '^hostname ', ''
        }
        if (-not $keyHost) { throw 'Could not determine the configured SSH host' }
    }
    while ($true) {
        if ($TailscaleHost) {
            & $ssh @tunnelArgs -o "HostName=$TailscaleHost" -o "HostKeyAlias=$keyHost" $SshAlias
        }
        & $ssh @tunnelArgs $SshAlias
        Start-Sleep -Seconds 5
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
