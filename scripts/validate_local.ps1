# Run from the repository root in PowerShell.
# Does not access a microphone or start Ollama, Docker, or Piper.
[CmdletBinding()]
param([switch]$SkipRust)
$ErrorActionPreference = 'Continue'
$failed = $false
$rustUnavailable = $false
$voiceEnvironmentNames = @(
    'VIBEOS_AUDIO_BACKEND',
    'VIBEOS_AUDIO_EXECUTABLE',
    'VIBEOS_VAD',
    'VIBEOS_VAD_AGGRESSIVENESS',
    'VIBEOS_STT_DEVICE',
    'VIBEOS_STT_COMPUTE_TYPE',
    'PICOVOICE_ACCESS_KEY',
    'PICOVOICE_SENSITIVITY'
)
function Invoke-Check {
    param([string]$Name, [scriptblock]$Command)
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    # Avoid accidentally reusing a native command's exit code from an earlier
    # check when this check itself invokes only PowerShell cmdlets.
    $global:LASTEXITCODE = 0
    try {
        & $Command
        $exitCode = $LASTEXITCODE
    } catch {
        Write-Host "FAILED: $Name ($($_.Exception.Message))" -ForegroundColor Red
        $script:failed = $true
        return
    }
    if ($exitCode -ne 0) {
        Write-Host "FAILED: $Name (exit $exitCode)" -ForegroundColor Red
        $script:failed = $true
    } else { Write-Host "PASSED: $Name" -ForegroundColor Green }
}
function Invoke-PythonRegression {
    param(
        [string]$Name,
        [string]$Python,
        [string[]]$PythonArgs
    )
    $savedEnvironment = @{}
    foreach ($environmentName in $script:voiceEnvironmentNames) {
        $savedEnvironment[$environmentName] = [Environment]::GetEnvironmentVariable($environmentName, 'Process')
        Remove-Item "Env:$environmentName" -ErrorAction SilentlyContinue
    }
    try {
        Invoke-Check $Name { & $Python @PythonArgs -m pytest -q }
    } finally {
        foreach ($environmentName in $script:voiceEnvironmentNames) {
            [Environment]::SetEnvironmentVariable(
                $environmentName,
                $savedEnvironment[$environmentName],
                'Process'
            )
        }
    }
}
$python = $null
if (Get-Command py -ErrorAction SilentlyContinue) { $python = 'py'; $pythonArgs = @('-3') }
elseif (Get-Command python -ErrorAction SilentlyContinue) { $python = 'python'; $pythonArgs = @() }
else { Write-Error 'Python was not found. Install Python 3.11.'; exit 2 }
if (-not $SkipRust -and -not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Warning 'Rust/Cargo was not found. Python checks will run, but Rust validation is incomplete.'
    $SkipRust = $true
    $rustUnavailable = $true
}
if (-not $SkipRust -and -not (Get-Command rustc -ErrorAction SilentlyContinue)) {
    Write-Warning 'Cargo is present but rustc is missing. Python checks will run, but Rust validation is incomplete.'
    $SkipRust = $true
    $rustUnavailable = $true
}
Invoke-Check 'Python 3.11 or newer' {
    & $python @pythonArgs -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
}
if ($failed) { Write-Error 'Python 3.11 or newer is required.'; exit 2 }
Invoke-Check 'Python version' { & $python @pythonArgs --version }
if (-not $SkipRust) {
    Invoke-Check 'Cargo version' { cargo --version }
    Invoke-Check 'Rust compiler version' { rustc --version }
}
Invoke-Check 'Python syntax compilation' { & $python @pythonArgs -m compileall -q vibe_os tests scripts }
Invoke-PythonRegression -Name 'Python regression tests with all optional voice backends disabled' -Python $python -PythonArgs $pythonArgs
if (-not $SkipRust) {
    Invoke-Check 'Check Rust formatting' { cargo fmt --manifest-path rust/Cargo.toml -- --check }
    Invoke-Check 'Rust unit tests' { cargo test --manifest-path rust/Cargo.toml }
    Invoke-Check 'Rust release build' { cargo build --release --manifest-path rust/Cargo.toml }
    Invoke-PythonRegression -Name 'Python regression tests with Rust binary present and all optional voice backends disabled' -Python $python -PythonArgs $pythonArgs
    Invoke-Check 'Rust sidecar and Python adapter protocol integration' { & $python @pythonArgs scripts/test_rust_sidecar.py }
}
if ($failed) { Write-Host "`nOne or more checks failed. Keep the output and fix the first failure." -ForegroundColor Red; exit 1 }
Write-Host "`nAll checks that were available have passed." -ForegroundColor Green
if ($rustUnavailable) {
    Write-Host 'Rust checks were NOT run. Install the stable Rust toolchain and rerun this script.' -ForegroundColor Yellow
    exit 3
}
if ($SkipRust) { Write-Host 'Rust checks were explicitly skipped by request (-SkipRust).' }
