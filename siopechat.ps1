$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Script = Join-Path $Root 'siopechat.py'
if ([string]::IsNullOrEmpty($env:SIOPECHAT_PORTABLE)) {
    $env:SIOPECHAT_PORTABLE = '1'
}
if ([string]::IsNullOrEmpty($env:SIOPECHAT_PORTABLE_ROOT)) {
    $env:SIOPECHAT_PORTABLE_ROOT = $Root
}

function Get-PythonVersion {
    param([string]$Interpreter, [string[]]$PrefixArgs = @())
    $Output = & $Interpreter @PrefixArgs -c 'import sys; print(".".join(map(str, sys.version_info[:3])))' 2>$null
    if ($LASTEXITCODE -ne 0 -or $Output -notmatch '^(\d+)\.(\d+)\.(\d+)$') {
        return $null
    }
    return [Version]::new([int]$Matches[1], [int]$Matches[2], [int]$Matches[3])
}

function Resolve-EnvPython {
    param([string]$Dir)
    foreach ($Rel in @('Scripts\python.exe', 'python.exe')) {
        $Candidate = Join-Path $Dir $Rel
        if (Test-Path -LiteralPath $Candidate -PathType Leaf) {
            return $Candidate
        }
    }
    return $null
}

$PythonExe = $null
$PythonArgs = @()

if ($null -ne [Environment]::GetEnvironmentVariable('SIOPECHAT_VENV')) {
    $ConfiguredEnvironment = [Environment]::GetEnvironmentVariable('SIOPECHAT_VENV')
    if ([string]::IsNullOrWhiteSpace($ConfiguredEnvironment)) {
        throw 'SIOPECHAT_VENV is set but empty. Set it to a virtual-environment directory.'
    }
    $TargetDir = if ([IO.Path]::IsPathRooted($ConfiguredEnvironment)) { $ConfiguredEnvironment } else { Join-Path $Root $ConfiguredEnvironment }
    $Candidate = Resolve-EnvPython $TargetDir
    if (-not $Candidate) {
        throw "No Python interpreter found inside SIOPECHAT_VENV ($TargetDir)."
    }
    $Version = Get-PythonVersion $Candidate
    if ($null -eq $Version -or $Version -lt [Version]'3.10') {
        throw "SIOPECHAT_VENV must point to Python 3.10+ (found $Version)."
    }
    $PythonExe = $Candidate
}
else {
    foreach ($Name in @('python', '.venv', 'venv', 'env')) {
        $Candidate = Resolve-EnvPython (Join-Path $Root $Name)
        if ($Candidate) {
            $Version = Get-PythonVersion $Candidate
            if ($null -ne $Version -and $Version -ge [Version]'3.10') {
                $PythonExe = $Candidate
                break
            }
        }
    }

    if (-not $PythonExe) {
        foreach ($Cmd in @('python', 'python3')) {
            $Found = Get-Command $Cmd -ErrorAction SilentlyContinue
            if ($Found) {
                $Version = Get-PythonVersion $Found.Source
                if ($null -ne $Version -and $Version -ge [Version]'3.10') {
                    $PythonExe = $Found.Source
                    break
                }
            }
        }
    }

    if (-not $PythonExe) {
        $PyLauncher = Get-Command 'py' -ErrorAction SilentlyContinue
        if ($PyLauncher) {
            $Version = Get-PythonVersion $PyLauncher.Source @('-3')
            if ($null -ne $Version -and $Version -ge [Version]'3.10') {
                $PythonExe = $PyLauncher.Source
                $PythonArgs = @('-3')
            }
        }
    }
}

if (-not $PythonExe) {
    throw "No Python 3.10+ interpreter found. Install Python 3.10+ or install via 'uv tool install siopechat'."
}

& $PythonExe @PythonArgs $Script @args
exit $LASTEXITCODE
