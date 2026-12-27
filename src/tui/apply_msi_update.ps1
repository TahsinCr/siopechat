$ErrorActionPreference = 'Stop'
$updatesDir = Join-Path $env:LOCALAPPDATA 'SiopeChat\updates'
$pendingPath = Join-Path $updatesDir 'pending.json'
if (-not (Test-Path -LiteralPath $pendingPath)) { exit 0 }

$logPath = Join-Path $updatesDir 'msi-update.log'
$msiPath = $null
try {
    $pending = Get-Content -LiteralPath $pendingPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $version = [string]$pending.version
    $msiPath = [string]$pending.msi_path
    $expectedSha = ([string]$pending.sha256).ToLowerInvariant()
    $installDir = [string]$pending.install_dir

    if (-not $msiPath -or -not (Test-Path -LiteralPath $msiPath)) {
        throw 'Staged installer file is missing.'
    }
    if (-not $expectedSha -or $expectedSha.Length -ne 64) {
        throw 'Missing or invalid SHA256 checksum.'
    }

    Write-Host "[SiopeChat] Installing update v$version..."
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($msiPath)
    try {
        $actualSha = ([System.BitConverter]::ToString($sha.ComputeHash($fs))).Replace('-', '').ToLowerInvariant()
    } finally {
        $fs.Dispose()
        $sha.Dispose()
    }
    if ($actualSha -ne $expectedSha) {
        throw "SHA256 mismatch (expected $expectedSha, got $actualSha)."
    }

    if ($installDir) {
        $normRoot = [IO.Path]::GetFullPath($installDir).TrimEnd('\') + '\'
        $procs = Get-Process -Name 'siopechat-daemon' -ErrorAction SilentlyContinue | Where-Object {
            try {
                $_.Path -and $_.Path.StartsWith($normRoot, [System.StringComparison]::OrdinalIgnoreCase)
            } catch {
                $false
            }
        }
        if ($procs) {
            Write-Host '[SiopeChat] Stopping background daemon...'
            $procs | Stop-Process -ErrorAction SilentlyContinue
            $deadline = (Get-Date).AddSeconds(5)
            while ((Get-Date) -lt $deadline) {
                $alive = $procs | Where-Object { -not $_.HasExited }
                if (-not $alive) { break }
                Start-Sleep -Milliseconds 150
            }
            $alive = $procs | Where-Object { -not $_.HasExited }
            if ($alive) {
                $alive | Stop-Process -Force -ErrorAction SilentlyContinue
                Start-Sleep -Milliseconds 300
            }
        }
    }

    Write-Host '[SiopeChat] Applying update silently...'
    $msiArgs = @('/i', "`"$msiPath`"", '/qn', '/norestart', '/l*v', "`"$logPath`"")
    $proc = Start-Process -FilePath 'msiexec.exe' -ArgumentList $msiArgs -Wait -PassThru -NoNewWindow
    $rc = $proc.ExitCode
    if ($rc -ne 0 -and $rc -ne 3010) {
        throw "Windows Installer exited with code $rc. Log: $logPath"
    }
    Write-Host "[SiopeChat] Update v$version installed. Starting SiopeChat..."
} catch {
    Write-Host "[SiopeChat] Update failed: $($_.Exception.Message)" -ForegroundColor Red
} finally {
    Remove-Item -LiteralPath $pendingPath -Force -ErrorAction SilentlyContinue
    if ($msiPath -and (Test-Path -LiteralPath $msiPath)) {
        Remove-Item -LiteralPath $msiPath -Force -ErrorAction SilentlyContinue
    }
}
