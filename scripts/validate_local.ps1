# Run from the repository root in PowerShell.
# Does not access a microphone or start Ollama, Docker, or Piper.
[CmdletBinding()]
param([switch]$SkipRust)
$ErrorActionPreference = 'Continue'
$failed = $false
$rustUnavailable = $false
function Invoke-Check {
    param([string]$Name, [scriptblock]$Command)
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) {
        Write-Host "FAILED: $Name (exit $LASTEXITCODE)" -ForegroundColor Red
        $script:failed = $true
    } else { Write-Host "PASSED: $Name" -ForegroundColor Green }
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
Invoke-Check 'Python syntax compilation' { & $python @pythonArgs -m compileall -q vibe_os tests scripts }
Invoke-Check 'Python regression tests' { & $python @pythonArgs -m pytest -q }
if (-not $SkipRust) {
    Invoke-Check 'Format Rust sources' { cargo fmt --manifest-path rust/Cargo.toml }
    Invoke-Check 'Rust unit tests' { cargo test --manifest-path rust/Cargo.toml }
    Invoke-Check 'Rust release build' { cargo build --release --manifest-path rust/Cargo.toml }
    Invoke-Check 'Rust sidecar protocol integration' { & $python @pythonArgs scripts/test_rust_sidecar.py }
}
if ($failed) { Write-Host "`nOne or more checks failed. Keep the output and fix the first failure." -ForegroundColor Red; exit 1 }
Write-Host "`nAll checks that were available have passed." -ForegroundColor Green
if ($rustUnavailable) {
    Write-Host 'Rust checks were NOT run. Install the stable Rust toolchain and rerun this script.' -ForegroundColor Yellow
    exit 3
}
if ($SkipRust) { Write-Host 'Rust checks were explicitly skipped by request (-SkipRust).' }
