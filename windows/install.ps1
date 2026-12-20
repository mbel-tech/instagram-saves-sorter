# Instagram sorter: one-time install on Windows 10 or 11.
#
# Run it in PowerShell (Start menu > type PowerShell > Enter) with:
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/mbel-tech/instagram-saves-sorter/main/windows/install.ps1 | iex"
# or, from a copy of the code:  powershell -ExecutionPolicy Bypass -File windows\install.ps1
#
# Safe to run again: it skips what is already done and updates the rest.
# What it does:
#   1. installs Python 3.12, Git and ffmpeg with winget (built into Windows) if they are missing
#   2. downloads the sorter to %USERPROFILE%\instagram-sorter (or updates it there)
#   3. installs the sorter with the AI, product-picture and Google Doc parts (for your user only)
#   4. asks for your Claude API key and keeps it as your Windows user variable ANTHROPIC_API_KEY
#   5. makes "Instagram sorter" on your Desktop; optionally starts it with Windows and turns on the weekly check
#   6. starts the sorter and opens it in your browser
$ErrorActionPreference = "Continue"  # native tools write to stderr; every step checks its own result

$RepoUrl = if ($env:SORTER_REPO_URL) { $env:SORTER_REPO_URL } else { "https://github.com/mbel-tech/instagram-saves-sorter.git" }
$Dest = if ($env:SORTER_HOME) { $env:SORTER_HOME } else { Join-Path $env:USERPROFILE "instagram-sorter" }

function Say($t)  { Write-Host ""; Write-Host $t -ForegroundColor Cyan }
function Ok($t)   { Write-Host "  OK  $t" -ForegroundColor Green }
function Fail($t) { Write-Host ""; Write-Host "Stopped: $t" -ForegroundColor Red; exit 1 }
function YesNo($q) { $a = Read-Host "  $q [y/N]"; return ($a -match '^(y|yes|s|si)$') }
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Have($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Winget-Install($id, $name) {
  if (-not (Have "winget")) { Fail "winget is missing. Install 'App Installer' from the Microsoft Store, then run this again." }
  Write-Host "  Installing $name (a Windows prompt may ask to allow it)..."
  winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements | Out-Null
  Refresh-Path
}

Say "1/6  Python 3.12, Git and ffmpeg"
$py312 = $false
if (Have "py") { & py -3.12 --version *> $null; $py312 = ($LASTEXITCODE -eq 0) }
if (-not $py312) { Winget-Install "Python.Python.3.12" "Python 3.12" }
& py -3.12 --version *> $null
if ($LASTEXITCODE -ne 0) { Fail "Python 3.12 did not install. Get it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again." }
if (-not (Have "git")) { Winget-Install "Git.Git" "Git" }
if (-not (Have "git")) { Fail "Git did not install. Get it from https://git-scm.com/download/win, then run this again." }
if (-not (Have "ffmpeg")) { Winget-Install "Gyan.FFmpeg" "ffmpeg" }
Ok "$(& py -3.12 --version), $(git --version)$(if (Have 'ffmpeg') { ', ffmpeg' } else { ' (ffmpeg: open a new PowerShell window later if videos fail)' })"

Say "2/6  The sorter's code in $Dest"
if (Test-Path (Join-Path $Dest ".git")) {
  git -C $Dest pull --ff-only
  if ($LASTEXITCODE -ne 0) { Fail "could not update $Dest (files edited by hand?). Run: git -C `"$Dest`" status" }
  Ok "updated"
} elseif (Test-Path $Dest) {
  Fail "$Dest exists but is not the sorter. Move it away or set SORTER_HOME to another folder."
} else {
  git clone --quiet $RepoUrl $Dest
  if ($LASTEXITCODE -ne 0) { Fail "could not download the sorter from $RepoUrl." }
  Ok "downloaded"
}
Set-Location $Dest

Say "3/6  The sorter and its AI parts (about 2 GB; this takes 10 to 20 minutes)"
& py -3.12 -m pip install --quiet --upgrade pip
& py -3.12 -m pip install --quiet -e ".[ai,products,gdocs]"
if ($LASTEXITCODE -ne 0) { Fail "the install of the Python parts failed (see the lines above). Run this script again." }
Ok "installed; start it with: py -m sorter"

Say "4/6  Your Claude API key"
$have = [Environment]::GetEnvironmentVariable("ANTHROPIC_API_KEY", "User")
if ($have -and $env:SORTER_NEW_KEY -ne "1") {
  Ok "already set (to change it, run this script with `$env:SORTER_NEW_KEY='1')"
} else {
  Write-Host "  Make one at https://console.anthropic.com/settings/keys (it starts with sk-ant-)."
  Write-Host "  Set a monthly spend limit there too (Settings > Limits). Press Enter to skip for now."
  $sec = Read-Host "  Paste the key (it is not shown)" -AsSecureString
  $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
  if ($key) {
    [Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", $key.Trim(), "User")
    $env:ANTHROPIC_API_KEY = $key.Trim()
    Remove-Variable key
    Ok "kept as your Windows user variable ANTHROPIC_API_KEY"
  } else {
    Write-Host "  Skipped. Run this script again later to add it."
  }
}

Say "5/6  Desktop icon, start with Windows, weekly check"
if (YesNo "Also start the sorter by itself when you log in to Windows?") {
  & py -3.12 -m sorter shortcut --startup
} else {
  & py -3.12 -m sorter shortcut --no-startup
}
if (YesNo "Turn on the weekly check (Sundays from 10:00: reads your newest saves, read-only, slowly)?") {
  & py -3.12 -m sorter schedule on
}

Say "6/6  Starting the sorter"
Write-Host "  It opens http://127.0.0.1:8765 in your browser."
Write-Host "  Next: open Settings there and drop your Instagram export zip on the Import box."
Write-Host "  To stop it, press Ctrl+C here. To start it again, double-click 'Instagram sorter' on your Desktop."
& py -3.12 -m sorter --open
