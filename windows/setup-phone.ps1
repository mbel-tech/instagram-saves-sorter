# Instagram sorter: the phone page and iPhone widget, part 1 of 2 (the Cloudflare bits a script can do).
# Run after windows\install.ps1, in PowerShell:
#   powershell -ExecutionPolicy Bypass -File $env:USERPROFILE\instagram-sorter\windows\setup-phone.ps1
# Part 2 (locking the page with Cloudflare Access) is done by hand in the browser: see WINDOWS-SETUP.md, step 7.
$ErrorActionPreference = "Continue"  # native tools write to stderr; every step checks its own result
function Say($t)  { Write-Host ""; Write-Host $t -ForegroundColor Cyan }
function Ok($t)   { Write-Host "  OK  $t" -ForegroundColor Green }
function Fail($t) { Write-Host ""; Write-Host "Stopped: $t" -ForegroundColor Red; exit 1 }

& py -3.12 -c "import sorter" *> $null
if ($LASTEXITCODE -ne 0) { Fail "run windows\install.ps1 first." }

Say "1/4  Node.js (runs Cloudflare's upload tool)"
if (-not (Get-Command npx.cmd -ErrorAction SilentlyContinue)) {
  winget install --id OpenJS.NodeJS.LTS --exact --silent --accept-package-agreements --accept-source-agreements | Out-Null
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
if (-not (Get-Command npx.cmd -ErrorAction SilentlyContinue)) { Fail "Node.js did not install. Get the LTS from https://nodejs.org, then run this again." }
Ok "node $(node --version)"

Say "2/4  Log in to Cloudflare (a browser window opens; make a free account there if you have none)"
& npx.cmd --yes wrangler@4 login

Say "3/4  Your page's name"
Write-Host "  Lowercase letters, digits and dashes. Your page will be https://<name>.pages.dev"
$Name = Read-Host "  Name"
if ($Name -notmatch '^[a-z0-9][a-z0-9-]{0,57}$') { Fail "'$Name' is not a valid name (lowercase letters, digits, dashes)." }
& npx.cmd --yes wrangler@4 pages project create $Name --production-branch main
if ($LASTEXITCODE -ne 0) { Write-Host "  (If it says the project exists already, that's fine when it is yours.)" }
& npx.cmd --yes wrangler@4 kv namespace create "$Name-taps"
if ($LASTEXITCODE -ne 0) { Write-Host "  (If it says the store exists already, that's fine.)" }
Ok "Cloudflare project $Name and tap store $Name-taps"

Say "4/4  Tell the sorter the name"
$code = @'
import json, sys
from sorter import config
p = config.data_dir() / "publish.json"
p.parent.mkdir(parents=True, exist_ok=True)
try:
    d = json.loads(p.read_text(encoding="utf-8"))
except (OSError, ValueError):
    d = {}
d["cloudflare_project"] = sys.argv[1]
p.write_text(json.dumps(d, indent=2), encoding="utf-8")
print(f"  OK  wrote {p}")
'@
& py -3.12 -c $code $Name

Write-Host ""
Write-Host "Not done yet. Do NOT press Publish until the page is locked." -ForegroundColor Yellow
Write-Host "Open WINDOWS-SETUP.md, step 7 ('Lock the phone page'), and follow it in the browser. About 10 minutes."
Write-Host "Your project name is: $Name"
