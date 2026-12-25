<#
.SYNOPSIS
  Automated walk of the legacy TheTVDB v1 surface for mptvseries_api, mirroring CURL_TESTING.md steps 1-13.

.DESCRIPTION
  Windows counterpart of curl_test.sh. Every manual curl step in CURL_TESTING.md is run in order, with the
  expectations asserted by the script instead of by eye, and a report written at the end (console + markdown).

  WHY THIS IS PowerShell BUT STILL REAL curl
    HTTP here is always `curl.exe` (ships with Windows 10/11) driven with an argument array. This script never
    calls Invoke-WebRequest or Invoke-RestMethod: those normalise headers, follow redirects silently and decode
    bodies, which is exactly how a defect hides. curl.exe sends what the plugin sends and gets back what the
    plugin gets back.

  WHERE THIS LIVES, AND WHY THAT MATTERS
    scripts/curl_test.ps1, tracked in git next to its Linux counterpart curl_test.sh. Both used to sit at the
    repository root; they moved so a debugging session can find them from one obvious place, and so `git archive`
    carries them into the source zip (the thing you extract on the PC). They are NOT in the sdist or wheel:
    pyproject's include list decides that, and tests/test_packaging.py polices the wheel half of the posture.
    -RunPytest runs the suite at the REPOSITORY ROOT resolved from this file's own location -- running it from
    scripts/ would collect nothing and read as a green run.

  WHY THE ASSERTIONS ARE NOT findstr
    The proxy emits one-line XML (xmlout.to_bytes does not pretty-print). `findstr /c:"<mirrorpath>"` counts
    LINES, so it answers "found" for a full document and "not found"/one line for an empty one - the same
    failure you hit on Linux with `grep -c`, which always returned 1. So every check below parses the saved
    body with .NET XmlDocument (the very parser MP-TVSeries uses) and counts NODES: `<Languages />` measures 0,
    a real language table measures 10. That is the number that matters.

.PARAMETER Base
  Proxy base URL, no trailing slash. Default http://127.0.0.1:8443

.PARAMETER Key
  Legacy apikey segment placed in the URL. Any non-empty string; the proxy accepts and ignores it.

.PARAMETER Work
  Scratch directory for downloads and saved bodies. Default C:\tvdbtest

.PARAMETER Report
  Markdown report path. Default <Work>\curl-test-report-<timestamp>.md

.PARAMETER Version
  Build you expect to be testing; /healthz is asked which build it is. If omitted it is read from
  src/mptvseries_api/__init__.py beside this script (the same anchored line hatchling reads), so a copy
  inside the source zip expects the version that zip contains. With neither -Version nor a readable
  __version__, the check reports WARN instead of guessing.

.PARAMETER Series / AltLanguage / SearchTerm
  Fixtures. Default 81189 (Breaking Bad) / de / "breaking bad"

.PARAMETER Insecure
  Pass -k to curl for a self-signed/mkcert certificate.

.PARAMETER LogPath
  Server log to inspect. If omitted the script finds it by canary: it sends one request carrying a unique
  token and keeps only a candidate log that actually contains it - guessing a path can silently read an old
  run's log and make every log check pass against a file the server is not writing.

.EXAMPLE
  # From the repository root (or the extracted source-zip root) - how CURL_TESTING.md tells you to run it:
  scripts\curl_test.ps1
  scripts\curl_test.ps1 -Base https://localhost:8443 -Insecure -Series 7880
  scripts\curl_test.ps1 -Work C:\tvdbtest -LogPath C:\tvdb\logs\mptvseries_api.log -RunPytest
  # From inside scripts\ it works too; -RunPytest still runs the suite at the repository root.

.NOTES
  Exit codes (the repo's convention, trap 39's family: "not checked" is never "checked and clean"):
    0  every check passed (warnings allowed, and listed in the report)
    1  at least one FAIL - a real defect in what you are testing
    2  NOTHING WAS CHECKED: curl.exe missing, server unreachable, or bad usage. Never read 2 as a pass.

  Two checks describe behaviour CURL_TESTING.md promises. As of 0.1.5 the proxy DOES both: an unmatched path
  answers 404 as XML, and the plugin's apikey no longer appears in the log. On an older build they FAIL with
  the affected version named, so a red line reads as "known, here is the cause" rather than as a new mystery.
  They are not downgraded to PASS: a check that cannot fail is no longer a claim.

  The .ps1 stays plain ASCII including its comments. A non-ASCII character in it is a defect, not a style
  choice (see the PowerShell 5.1 note below): an earlier revision carried a section-sign in a comment here,
  which is exactly the mangling this rule exists to prevent.

  Runs on Windows PowerShell 5.1 and PowerShell 7.x. Written in plain ASCII on purpose: PowerShell 5.1 reads a
  .ps1 without a BOM using the ANSI code page, and non-ASCII comment characters arrive mangled.
#>
[CmdletBinding()]
param(
    [string]$Base = 'http://127.0.0.1:8443',
    [string]$Key = 'testkey',
    [string]$Work = 'C:\tvdbtest',
    [string]$Report = '',
    [string]$Version = '',
    [int]$Series = 81189,
    [string]$AltLanguage = 'de',
    [string]$SearchTerm = 'breaking bad',
    [int]$BadSeries = 999999999,
    [int]$Timeout = 45,
    [switch]$Insecure,
    [string]$LogPath = '',
    [switch]$RunPytest
)

$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------------ which build this expects
# Same priority as curl_test.sh: explicit -Version wins, otherwise read __version__ from the checkout or
# source zip this script sits inside, otherwise expect nothing and say so. A literal version here would be
# a second copy of a fact that has exactly one source (CHANGELOG 'Versioning'), and it rots on the first
# release: this file carried 0.1.4 as a literal while the tree had moved on.
$scriptRoot = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $PSCommandPath }
$repoRoot = Split-Path -Parent $scriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $repoRoot 'pyproject.toml'))) { $repoRoot = '' }
$versionSource = 'flag'
if (-not $Version) {
    $initFile = if ($repoRoot) { Join-Path $repoRoot 'src\mptvseries_api\__init__.py' } else { '' }
    $line = if ($initFile -and (Test-Path -LiteralPath $initFile)) {
        Get-Content -LiteralPath $initFile | Select-String -Pattern '^__version__ = "([^"]+)"$' | Select-Object -First 1
    } else { $null }
    if ($line) { $Version = $line.Matches[0].Groups[1].Value; $versionSource = $initFile } else { $versionSource = 'none (no __version__ readable beside this script)' }
}

$Base = $Base.TrimEnd('/')
if (-not (Test-Path -LiteralPath $Work)) { New-Item -ItemType Directory -Path $Work -Force | Out-Null }
$Body = Join-Path $Work '_body.bin'
$Hdrs = Join-Path $Work '_headers.txt'

# --------------------------------------------------------------------- toolchain
$curlExe = (Get-Command curl.exe -ErrorAction SilentlyContinue).Source
if (-not $curlExe) {
    Write-Host 'curl.exe is required and was not found - nothing checked (exit 2).' -ForegroundColor Red
    Write-Host 'Windows 10/11 ship it in C:\Windows\System32; if it was removed, restore it or reinstall.'
    exit 2
}
try { Add-Type -AssemblyName System.IO.Compression.FileSystem } catch { }
if (-not ('System.IO.Compression.ZipFile' -as [type])) {
    Write-Host 'System.IO.Compression is unavailable, so the .zip endpoints cannot be opened - nothing checked (exit 2).' -ForegroundColor Red
    exit 2
}

# --------------------------------------------------------------------- result recording
$results = New-Object System.Collections.ArrayList
$seq = 0

function Add-Result {
    param([string]$Status, [string]$Name, [string]$Expected, [string]$Actual, [string]$Hint = '', [string]$Note = '')
    # One-line, pipe-free rendering: a body preview contains newlines and some names contain '|', both of
    # which split a markdown table row into extra columns (measured in the bash version - six rows rendered
    # as two). Everything that reaches the report goes through here.
    # Store the readable text. Markdown escaping of '|' happens only where the table is written (Convert-Cell),
    # so the console output keeps "XML|Banners|Zip" instead of leaking a backslash into it.
    $clean = { param($s) if ($null -eq $s) { return '' } (($s -replace '[\r\n]+', ' ') -replace '\s{2,}', ' ').Trim() }
    $name = & $clean $Name; $expected = & $clean $Expected; $actual = & $clean $Actual
    $script:seq++
    $id = 'T{0:D2}' -f $script:seq
    [void]$results.Add([pscustomobject]@{ Id = $id; Status = $Status; Name = $name; Expected = $expected; Actual = $actual; Hint = $Hint; Note = $Note })
    $colour = 'Green'
    if ($Status -eq 'FAIL') { $colour = 'Red' } elseif ($Status -eq 'WARN') { $colour = 'Yellow' } elseif ($Status -eq 'SKIP') { $colour = 'DarkGray' }
    Write-Host ("{0,-5} {1,-4} {2}" -f $id, $Status, $name) -ForegroundColor $colour
    if ($Status -ne 'PASS') { Write-Host ("        expected {0} | got {1}" -f $expected, $actual) }
}

# --------------------------------------------------------------------- HTTP via real curl.exe
function Invoke-CurlExe {
    param([string]$Method, [string]$Url)
    # Named $curlArgs, not $args: $args is a PowerShell automatic variable and shadowing it inside a function
    # is the kind of thing that reads fine until someone adds a positional parameter and it breaks quietly.
    $curlArgs = @('-sS', '--max-time', "$Timeout")
    if ($Insecure) { $curlArgs += '-k' }
    # HEAD uses --head, not -X HEAD: curl.exe with -X HEAD keeps waiting for a body that never arrives and
    # stalls until the read timeout, reporting failure against a server that answered perfectly.
    if ($Method -eq 'HEAD') { $curlArgs += '--head' } else { $curlArgs += @('-X', $Method) }
    $curlArgs += @('-o', $Body, '-D', $Hdrs, '-w', '%{http_code}')
    # Redirects are deliberately NOT followed (-L absent). A 3xx on /banners/ is itself the defect step 9 hunts
    # for; following it would turn a failing check into a passing one and hide the redirect entirely.
    # curl's own diagnostics go to a file rather than being merged into stdout, because `2>&1` would let an
    # error line land where %{http_code} was expected and produce status 000 for a reachable server.
    $errFile = Join-Path $Work '_curlerr.txt'
    $code = (& $curlExe @curlArgs $Url 2>$errFile | Select-Object -Last 1)
    $status = if ($code -match '^\d{3}$') { $code } else { '000' }
    return [pscustomobject]@{ Status = [int]$status; BodyFile = $Body; HeaderFile = $Hdrs }
}

function Save-Body { param([string]$Dest) Copy-Item -LiteralPath $Body -Destination $Dest -Force }

# --------------------------------------------------------------------- XML assertions
# Parse with .NET XmlDocument - the same parser MP-TVSeries uses - and count nodes. findstr/grep count lines,
# and these documents are one line long.
function Read-Xml {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $doc = New-Object System.Xml.XmlDocument
    try { $doc.Load($Path); return $doc } catch { return $null }
}

function Xml-Count { param($Doc, [string]$XPath) if ($null -eq $Doc) { return -1 } return @($Doc.SelectNodes($XPath)).Count }
function Xml-Text { param($Doc, [string]$XPath) if ($null -eq $Doc) { return '' } $n = $Doc.SelectSingleNode($XPath); if ($null -eq $n) { return '' }; return $n.InnerText }

# The plugin's own failure mode, checked the way the plugin would hit it: FirstChild.NextSibling is the root,
# and it is null when the XML declaration is missing. This is a direct test of guide step 7(a), not a proxy for it.
function Test-Declaration {
    param([string]$Path)
    $doc = New-Object System.Xml.XmlDocument
    try { $doc.Load($Path) } catch { return [pscustomobject]@{ Ok = $false; Why = 'XmlDocument.Load threw: ' + $_.Exception.Message } }
    $root = $doc.FirstChild.NextSibling
    if ($null -eq $root) { return [pscustomobject]@{ Ok = $false; Why = 'FirstChild.NextSibling is null (no declaration): the plugin parses this as no data' } }
    return [pscustomobject]@{ Ok = $true; Root = $root.Name }
}



# --------------------------------------------------------------------- zip helpers (.NET, no unzip needed)
function Open-Zip { param([string]$Path) if (-not (Test-Path -LiteralPath $Path)) { return $null } try { return [System.IO.Compression.ZipFile]::OpenRead($Path) } catch { return $null } }
function Zip-Entries { param($Zip) if ($null -eq $Zip) { return @() }; return @($Zip.Entries | ForEach-Object { $_.FullName }) }
function Zip-EntryText {
    param($Zip, [string]$Name)
    if ($null -eq $Zip) { return '' }
    $entry = $Zip.GetEntry($Name); if ($null -eq $entry) { return '' }
    $reader = New-Object System.IO.StreamReader($entry.Open()); try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
}
function Zip-WriteEntry {
    param($Zip, [string]$Name, [string]$Dest)
    if ($null -eq $Zip) { return $false }
    $entry = $Zip.GetEntry($Name); if ($null -eq $entry) { return $false }
    $src = $entry.Open(); $dst = [System.IO.File]::Create($Dest)
    try { $src.CopyTo($dst) } finally { $dst.Dispose(); $src.Dispose() }
    return $true
}

# --------------------------------------------------------------------- header helpers
function Get-Header { param([string]$Name, [string]$Path) if (-not (Test-Path -LiteralPath $Path)) { return '' } (Get-Content -LiteralPath $Path | Where-Object { $_ -match ('^\s*' + [regex]::Escape($Name) + '\s*:') } | Select-Object -First 1) -replace ('^\s*' + [regex]::Escape($Name) + '\s*:\s*'), '' }
function Get-ContentType { param([string]$Path = $Hdrs) Get-Header -Name 'Content-Type' -Path $Path }

# Pull one `name=value` integer out of a diagnostic header value. Returns '' when the pair is absent, so a
# caller can tell "the server did not say" apart from "the server said zero" - folding those together is the
# same mistake that made an empty document indistinguishable from a failed upstream call.
function Get-HeaderInt { param([string]$Header, [string]$Key)
    if ([string]::IsNullOrEmpty($Header)) { return '' }
    $m = [regex]::Match($Header, ([regex]::Escape($Key) + '=([0-9]+)'))
    if (-not $m.Success) { return '' }
    return $m.Groups[1].Value
}

# Body preview for report lines: one line, capped. The full body always stays on disk under $Work.
function Get-Preview {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return '(no body saved)' }
    $raw = Get-Content -LiteralPath $Path -Raw
    if ([string]::IsNullOrWhiteSpace($raw)) { return '(empty body)' }
    $oneLine = ($raw -replace '[\r\n]+', ' ').Trim()
    if ($oneLine.Length -gt 70) { return $oneLine.Substring(0, 70) + '...' }
    return $oneLine
}

# Runs the suite that ships inside the source zip, from this script's own directory: it tests the package
# sitting next to this file, which is what "the build you just extracted" means here.
function Invoke-SuiteCheck {
    if (-not $RunPytest) { return $null }
    # The suite lives at the REPOSITORY ROOT, not next to this script. $repoRoot was resolved from
    # $PSScriptRoot during startup; re-deriving it here from the script's own directory would point pytest at
    # scripts/, which holds no tests -- a run that collects nothing and still exits 0 reads as "the suite agrees".
    $root = if ($repoRoot) { $repoRoot } else { Split-Path -Parent $PSCommandPath }
    if (-not (Test-Path -LiteralPath (Join-Path $root 'tests'))) {
        return [pscustomobject]@{ Ok = $false; Summary = "no tests/ directory at $root - this copy is not inside a checkout or extracted source zip" }
    }
    # Windows has no bare `pytest` guarantee; `python -m pytest` is the form that always works in a venv.
    $py = $null; $preArgs = @()
    $runner = Get-Command pytest.exe -ErrorAction SilentlyContinue
    if ($runner) { $py = $runner.Source } else {
        foreach ($c in @('python', 'py')) {
            $found = Get-Command $c -ErrorAction SilentlyContinue
            if ($found) { $py = $found.Source; $preArgs = @('-m', 'pytest'); break }
        }
    }
    if (-not $py) { return [pscustomobject]@{ Ok = $false; Summary = 'python/pytest not found on PATH' } }
    $outFile = Join-Path $Work 'pytest.out'
    # No `-q` here: pyproject's addopts already supplies it, and a second -q suppresses the summary line
    # entirely (measured: plain `pytest` prints a summary - "281 passed, 4 skipped" on the tree as of 2026-10-25
    # evening, "254 passed, 4 skipped" at the v0.1.5 tag - while
    # `pytest -q tests` prints no number). Traps 18/55 - easy to walk into blind. The number is
    # a measurement, not an assertion: the check reads whatever summary the run printed. ASCII on purpose here:
    # see the PowerShell 5.1 note in the comment block at the top of this file.
    $out = & $py @preArgs (Join-Path $root 'tests') 2>&1 | Tee-Object -FilePath $outFile
    $code = $LASTEXITCODE
    $summary = ($out | Where-Object { $_ -match '\d+ passed|\d+ failed|no tests ran|INTERNALERROR' } | Select-Object -Last 1)
    if (-not $summary) { $summary = "exit $code (no summary line captured - see $outFile)" } else { $summary = "$summary (exit $code)" }
    return [pscustomobject]@{ Ok = ($code -eq 0); Summary = $summary }
}

# ===================================================================== preflight
Write-Host 'mptvseries_api curl test (Windows / PowerShell driving real curl.exe)'
Write-Host ("base={0} key={1} series={2} work={3}" -f $Base, $Key, $Series, $Work)
Write-Host '----------------------------------------------------------------------'

$probe = Invoke-CurlExe -Method GET -Url "$Base/healthz"
if ($probe.Status -eq 0) {
    Write-Host ''
    Write-Host "SERVER NOT REACHABLE at $Base - nothing was checked (exit 2)." -ForegroundColor Red
    Write-Host 'Start it first:  mptvseries-api check ; mptvseries-api serve   (CURL_TESTING.md step 0)'
    Write-Host 'For a TLS server add -Insecure.'
    exit 2
}

# --------------------------------------------------------------------- step 1 healthz + version
if ($probe.Status -eq 200) {
    Add-Result PASS 'healthz answers JSON 200' 'HTTP 200 + application/json' ('HTTP 200 / ' + (Get-ContentType))
} else {
    Add-Result FAIL 'healthz answers JSON 200' 'HTTP 200 + application/json' ("HTTP $($probe.Status) / " + (Get-ContentType)) 'something other than the app is answering on this port; check the port and TLS mode (-Insecure)'
}

Save-Body (Join-Path $Work 'healthz.json')
$health = $null
try { $health = Get-Content -LiteralPath (Join-Path $Work 'healthz.json') -Raw | ConvertFrom-Json } catch { }
$actualVersion = ''
if ($health -and $health.version) { $actualVersion = [string]$health.version }
if (-not $Version) {
    # Nothing to compare against. WARN, never FAIL: the server has done nothing wrong, this script simply
    # cannot say which build it is. Pass -Version X.Y.Z, or run the copy that ships in the source zip.
    Add-Result WARN 'build under test is identified' 'a version to compare against' ("server says $actualVersion; expected unknown ($versionSource)") 'pass -Version X.Y.Z, or run the copy of this script that ships in the source zip so __version__ is readable beside it'
} elseif ($actualVersion -eq $Version) {
    Add-Result PASS "build under test is $Version" "version $Version" "version $actualVersion"
} elseif ($actualVersion) {
    Add-Result WARN "build under test is $Version" "version $Version" "version $actualVersion" 'you are testing a different build than -Version says; every other result describes whatever is serving this port'
} else {
    Add-Result FAIL "build under test is $Version" 'a version field in the /healthz JSON' 'no version field' '/healthz must name the build (guide step 1) or no other result can be attributed to it'
}

# Route inventory: proves the artifact you extracted registers the routes the guide assumes.
$r = Invoke-CurlExe -Method GET -Url "$Base/debug/routes"
Save-Body (Join-Path $Work 'routes.json')
$routesRaw = ''
if (Test-Path -LiteralPath (Join-Path $Work 'routes.json')) { $routesRaw = Get-Content -LiteralPath (Join-Path $Work 'routes.json') -Raw }
foreach ($want in @('/mirrors.xml', '/languages.xml', '/GetSeries.php', '/series/{series_id}/all/{language}', '/updates/updates_{update_type}.zip', '/banners/{path:path}')) {
    if ($routesRaw.Contains($want)) { Add-Result PASS "route registered: $want" 'present in /debug/routes' 'present' }
    else { Add-Result FAIL "route registered: $want" 'present in /debug/routes' 'absent' "the package being served does not register this route - wrong build, or an older zip than $Version" }
}

# Credentials health: a 401 on a data endpoint is a credential problem, not a proxy bug (guide step 11).
$credState = ''
if ($health -and $health.credentials) { $credState = [string]$health.credentials.upstream }
if ($credState -eq 'authenticated') {
    Add-Result PASS "proxy's own v4 credentials work (/login)" 'credentials.upstream = authenticated' 'authenticated'
} else {
    Add-Result WARN "proxy's own v4 credentials work (/login)" 'credentials.upstream = authenticated' ($credState + ' ' + [string]$health.credentials.detail) "run 'mptvseries-api check' first: with bad or expired .env credentials the failure-code checks below cannot mean what they claim"
}

# Which log file is THIS server writing? Found by evidence, not by a plausible path. A relative
# LOG_FILE resolves against the directory `serve` started in (docs/how-it-works.md, Logging), so guessing can
# open an older run's log and every log-based check then passes while reading a file the server never touches.
$canary = 'canary-' + (Get-Date).ToString('HHmmss') + '-' + (Get-Random)
[void](Invoke-CurlExe -Method GET -Url "$Base/api/$Key/mirrors.xml?canary=$canary")
$logFile = ''
$candidates = @($LogPath, (Join-Path $PWD 'logs\mptvseries_api.log'), '.\logs\mptvseries_api.log') | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
foreach ($c in $candidates) { if (-not $logFile -and (Select-String -LiteralPath $c -SimpleMatch -Pattern $canary -Quiet)) { $logFile = (Resolve-Path -LiteralPath $c).Path } }

# --------------------------------------------------------------------- step 2 mirrors.xml
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/mirrors.xml"
$mirrorFile = Join-Path $Work 'mirrors.xml'; Save-Body $mirrorFile
$mirrorDoc = Read-Xml $mirrorFile
$nPaths = Xml-Count $mirrorDoc '//mirrorpath'
if ($r.Status -eq 200 -and $nPaths -ge 1) {
    Add-Result PASS "mirrors.xml in the plugin's shape (/api/{key}/)" 'HTTP 200, XML, >=1 mirrorpath node' ("HTTP $($r.Status), $nPaths mirrorpath")
} else {
    Add-Result FAIL "mirrors.xml in the plugin's shape (/api/{key}/)" 'HTTP 200 with >=1 mirrorpath node' ("HTTP $($r.Status), $nPaths mirrorpath") 'if mirrors.xml is empty the plugin bails at Init() ("No mirrors received, nothing will be downloaded!") and every later step is moot'
}

$mirrorPath = Xml-Text $mirrorDoc '//mirrorpath'
$typeMask = Xml-Text $mirrorDoc '//typemask'

if ($mirrorPath) {
    if ($mirrorPath.EndsWith('/')) { Add-Result FAIL 'mirrorpath has no trailing slash' "no trailing '/' (AppendAPI adds one)" "'$mirrorPath'" 'the double slash becomes triple and the plugin builds a broken URL' }
    else { Add-Result PASS 'mirrorpath has no trailing slash' "no trailing '/'" "'$mirrorPath'" }
    if ($mirrorPath -match '^https://') { Add-Result PASS 'mirrorpath scheme is https (plugin force-upgrades http)' 'https://' $mirrorPath }
    else { Add-Result WARN 'mirrorpath scheme is https (plugin force-upgrades http)' 'https://' $mirrorPath 'MP-TVSeries rewrites http:// to https:// (DBOnlineMirrors.cs:136,166-168), so a plain-HTTP mirror is unreachable from the plugin even though curl likes it' }
} else {
    Add-Result SKIP 'mirrorpath has no trailing slash' 'see mirrors.xml' 'no mirrors.xml to read' 'the mirrors.xml check above failed'
}

if ($typeMask) {
    $bitsOk = $false; $maskInt = 0
    if ([int]::TryParse($typeMask, [ref]$maskInt)) { $bitsOk = (($maskInt -band 1) -ne 0) -and (($maskInt -band 2) -ne 0) -and (($maskInt -band 4) -ne 0) }
    if ($bitsOk) { Add-Result PASS 'typemask int-parses and carries XML|Banners|Zip' '7 (XML=1 | Banners=2 | Zip=4)' $typeMask }
    else { Add-Result FAIL 'typemask int-parses and carries XML|Banners|Zip' '7 (XML=1 | Banners=2 | Zip=4)' $typeMask 'CheckMirrorCapable (DBOnlineMirrors.cs:106-113) drops mirrors missing a needed bit, leaving zero usable mirrors' }
} else {
    Add-Result FAIL 'typemask int-parses and carries XML|Banners|Zip' '7 (1|2|4)' 'no typemask node' 'a null typemask makes DBOnlineMirrors discard the mirror entirely'
}

# --------------------------------------------------------------------- step 3 double slashes
$r = Invoke-CurlExe -Method GET -Url "$Base//api/$Key/mirrors.xml"
$slashDoc = Read-Xml $Body
$nPaths2 = Xml-Count $slashDoc '//mirrorpath'
if ($r.Status -eq 200 -and $nPaths2 -ge 1) {
    Add-Result PASS '//api/ (ZipInterface shape) is collapsed, not 404 or redirect' 'HTTP 200 + parseable XML body' ("HTTP $($r.Status), $nPaths2 mirrorpath")
} else {
    Add-Result FAIL '//api/ (ZipInterface shape) is collapsed, not 404 or redirect' 'HTTP 200 + parseable XML body' ("HTTP $($r.Status), $nPaths2 mirrorpath") 'a 307 here breaks the plugin''s plain GET; a 404 means the slash-collapsing middleware did not run. curl.exe was called without -L, so a redirect would show as its real 3xx code.'
}

# --------------------------------------------------------------------- step 4 key stripping + masking
foreach ($probeKey in @('whatever-key-123', '')) {
    if ($probeKey) { $url = "$Base/api/$probeKey/mirrors.xml"; $label = 'arbitrary apikey accepted' } else { $url = "$Base/api/mirrors.xml"; $label = 'keyless /api/ form accepted' }
    $r = Invoke-CurlExe -Method GET -Url $url
    $n = Xml-Count (Read-Xml $Body) '//mirrorpath'
    if ($r.Status -eq 200 -and $n -ge 1) { Add-Result PASS $label 'HTTP 200 + >=1 mirrorpath node' ("HTTP $($r.Status), $n mirrorpath") }
    else { Add-Result FAIL $label 'HTTP 200 + >=1 mirrorpath node' ("HTTP $($r.Status), $n mirrorpath") 'the legacy apikey segment must be accepted and stripped (app.py _split_key)' }
}

if ($logFile) {
    $leak = @(Select-String -LiteralPath $logFile -SimpleMatch -Pattern 'whatever-key-123')
    if ($leak.Count -eq 0) { Add-Result PASS 'plugin apikey never appears raw in the server log' "no 'whatever-key-123' anywhere in the log" "clean in $logFile" 'fixed in 0.1.5: CollapseSlashes now rewrites the scope uvicorn logs from, and its own line prints the masked path' }
    else { Add-Result FAIL 'plugin apikey never appears raw in the server log' "no 'whatever-key-123' anywhere in the log" ("{0} line(s) in {1}" -f $leak.Count, $logFile) "two sources measured in 0.1.4: our DEBUG 'path normalised' line printed the raw incoming path, and uvicorn's access line printed the scope it built (h11_impl.py:205-220 then :482-487) because the middleware mutated a COPY of it" 'MEASURED DEFECT in <=0.1.4, fixed in 0.1.5 - if you see this on >=0.1.5 the fix regressed' }
} else {
    Add-Result SKIP 'plugin apikey never appears raw in the server log' 'log file readable' 'no log found by canary probe' "pass -LogPath C:\path\mptvseries_api.log, or run this from the directory 'serve' was started in"
}

# --------------------------------------------------------------------- step 5 languages.xml
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/languages.xml"
$langFile = Join-Path $Work 'languages.xml'; Save-Body $langFile
$langDoc = Read-Xml $langFile
$rows = Xml-Count $langDoc '//Language'
$langHeader = Get-Header -Name 'x-mptvseries-api-languages' -Path $r.HeaderFile
$enRows = @(if ($langDoc) { $langDoc.SelectNodes('//abbreviation') | Where-Object { $_.InnerText -eq 'en' } }).Count
$threeLetter = @(if ($langDoc) { $langDoc.SelectNodes('//abbreviation') | Where-Object { $_.InnerText -match '^(eng|deu|fra|nld|ces|ger|fre)$' } }).Count
$badLen = @(if ($langDoc) { $langDoc.SelectNodes('//abbreviation') | Where-Object { $_.InnerText -notmatch '^[a-z]{2}$' } }).Count
$badId = 0
if ($langDoc) {
    foreach ($row in $langDoc.SelectNodes('//Language')) {
        $idNode = $row.SelectSingleNode('id')
        $parsed = 0
        if (-not $idNode -or -not [int]::TryParse($idNode.InnerText, [ref]$parsed) -or $parsed -eq 0) { $badId++ }
    }
}

if ($r.Status -eq 200 -and $rows -ge 1) { Add-Result PASS 'languages.xml returns rows (not an empty Languages root)' 'HTTP 200 + >=1 Language node' ("HTTP $($r.Status), $rows Language rows") }
else { Add-Result FAIL 'languages.xml returns rows (not an empty Languages root)' 'HTTP 200 + >=1 Language node' ("HTTP $($r.Status), $rows Language rows") "x-mptvseries-api-languages says '$langHeader'; GET /debug/languages names the reason as empty_because plus the field names upstream really sent. records=0 means upstream answered nothing (check credentials); records>0 with rows=0 means our filter dropped them, and payload_field_names shows which key names to look at. No log file is needed." }

# The oracle must be on the response. Until 0.1.6 these numbers existed only in a server log, and this
# harness's own Windows run reported 'log-based checks were skipped', which is why an empty languages.xml
# produced a hint nobody could follow.
if ($langHeader) { Add-Result PASS 'languages.xml carries the x-mptvseries-api-languages diagnostic header' 'header present with rows=/records=/code_keys= counts' $langHeader }
else { Add-Result FAIL 'languages.xml carries the x-mptvseries-api-languages diagnostic header' 'header present with rows=/records=/code_keys= counts' 'no such header in the response' 'without it an empty Languages root cannot be told apart from an upstream failure without the server log' }

# The header must describe THIS body: three views of one computation, or the reader is sent to fix the wrong thing.
$claimedRows = Get-HeaderInt -Header $langHeader -Key 'rows'
if ([string]::IsNullOrEmpty($claimedRows)) { Add-Result SKIP "the languages header's counts match the served document" 'header rows= == Language count' 'no rows= to compare' 'x-mptvseries-api-languages was absent (above)' }
elseif ($claimedRows -eq "$rows") { Add-Result PASS "the languages header's counts match the served document" "header rows= == Language count ($rows)" "rows=$claimedRows records=$(Get-HeaderInt -Header $langHeader -Key 'records') vs $rows rows in the body" }
else { Add-Result FAIL "the languages header's counts match the served document" "header rows= == Language count ($rows)" "rows=$claimedRows records=$(Get-HeaderInt -Header $langHeader -Key 'records') vs $rows rows in the body" 'a diagnostic that disagrees with what it describes is worse than none: this fix exists to remove exactly that' }

# GET /debug/languages: the words behind the counts, for an operator who has no server log and no source.
$d = Invoke-CurlExe -Method GET -Url "$Base/debug/languages"
$debugFile = Join-Path $Work 'debug_languages.json'; Save-Body $debugFile
$debugText = if (Test-Path -LiteralPath $debugFile) { Get-Content -LiteralPath $debugFile -Raw } else { '' }
$emptyBecause = ''
if ($debugText -match '"empty_because"\s*:\s*"([^"]*)"') { $emptyBecause = $matches[1] }
$fields = ''
if ($debugText -match '"payload_field_names"\s*:\s*\{([^}]*)\}') { $fields = $matches[1] -replace '"', '' -replace '\s', '' }
if ($d.Status -eq 200 -and $emptyBecause) { Add-Result PASS 'GET /debug/languages explains the emptiness (empty_because token)' 'HTTP 200 JSON with empty_because + payload_field_names' "HTTP $($d.Status), empty_because=$emptyBecause; upstream fields: $fields" }
elseif ($d.Status -eq 404 -or $d.Status -eq 405) { Add-Result FAIL 'GET /debug/languages explains the emptiness (empty_because token)' 'HTTP 200 JSON with empty_because + payload_field_names' "HTTP $($d.Status)" 'the route is not registered on this build; an empty languages.xml is again only explainable from a server log' }
else { Add-Result FAIL 'GET /debug/languages explains the emptiness (empty_because token)' 'HTTP 200 JSON with empty_because + payload_field_names' "HTTP $($d.Status), $(Get-ContentType $d.HeaderFile), body: " + (Get-Preview $debugFile) 'a diagnostics endpoint that answers XML or errors is lying about what kind of thing it is' }

if ($enRows -ge 1) { Add-Result PASS "languages.xml has a 2-letter 'en' abbreviation" ">=1 abbreviation with text 'en'" $enRows }
else { Add-Result FAIL "languages.xml has a 2-letter 'en' abbreviation" ">=1 abbreviation with text 'en'" $enRows 'the plugin''s language picker is keyed on this; without it there is no culture to select' }

if ($threeLetter -eq 0) { Add-Result PASS "v4's 3-letter codes do not leak into abbreviation" 'no eng/deu/fra/nld/ces values' 0 }
else { Add-Result FAIL "v4's 3-letter codes do not leak into abbreviation" 'no eng/deu/fra/nld/ces values' $threeLetter "new CultureInfo('eng') resolves to an empty EnglishName and GetLanguages.cs:68 drops the row, blanking the picker" }

if ($rows -ge 1) {
    # Do not use the -f operator on a string containing a regex brace: "...[a-z]{2}" -f $rows makes PowerShell
    # read {2} as a format argument and aborts with "Index ... must be less than the size of the argument list"
    # (measured). Concatenate when the text carries braces.
    # Interpolate, do not use '+' with an int on the left: PowerShell's '+' converts the RIGHT operand to a
    # number when the left one is an int, so "$rows + ' rows, none malformed'" aborts with "Cannot convert value
    # ... to type System.Int32" (measured). Braces also rule out -f, which reads {2} as a format argument.
    if ($badLen -eq 0) { Add-Result PASS 'every abbreviation is exactly two letters' "all $rows abbreviations match ^[a-z]{2}`$" "$rows rows, none malformed" }
    else { Add-Result FAIL 'every abbreviation is exactly two letters' 'all abbreviations match ^[a-z]{2}$' "$badLen malformed" 'rows whose culture name is empty are discarded by GetLanguages.cs:68 - publish only codes .NET resolves' }
    if ($badId -eq 0) { Add-Result PASS 'every language id is a non-zero int' 'all ids numeric and non-zero' 'none malformed' }
    else { Add-Result FAIL 'every language id is a non-zero int' 'all ids numeric and non-zero' "$badId malformed" 'id is the primary key the plugin stores; 0 is what C# reports for an absent one' }
} else {
    # Both dependents read the same document, so both must be reported. Skipping only one makes the total
    # shrink when the endpoint is broken, and a shrinking total reads as "a different harness" rather than
    # "this endpoint failed" (trap 99).
    Add-Result SKIP 'every abbreviation is exactly two letters' 'all abbreviations match ^[a-z]{2}$' 'no rows to check' 'languages.xml was empty (above)'
    Add-Result SKIP 'every language id is a non-zero int' 'all ids numeric and non-zero' 'no rows to check' 'languages.xml was empty (above)'
}

# --------------------------------------------------------------------- step 6 GetSeries.php (keyless by design)
$q = [uri]::EscapeDataString($SearchTerm)
$r = Invoke-CurlExe -Method GET -Url "$Base/api/GetSeries.php?seriesname=$q&language=en"
$searchFile = Join-Path $Work 'getseries.xml'; Save-Body $searchFile
$searchDoc = Read-Xml $searchFile
$ids = Xml-Count $searchDoc '//seriesid'
# Which of "no results", "records arrived but were unusable" or "we could not ask" actually happened:
# x-mptvseries-api-upstream carries hits=/published=/dropped_ids= on the response itself.
$searchHeader = Get-Header -Name 'x-mptvseries-api-upstream' -Path $r.HeaderFile
if ($r.Status -eq 200 -and $ids -ge 1) { Add-Result PASS "GetSeries.php (no apikey segment) finds '$SearchTerm'" 'HTTP 200 + >=1 seriesid node' ("HTTP $($r.Status), $ids seriesid") }
elseif ($r.Status -ge 502 -and $r.Status -le 504) { Add-Result FAIL "GetSeries.php (no apikey segment) finds '$SearchTerm'" 'HTTP 200 + >=1 seriesid node' ("HTTP $($r.Status), " + $searchHeader) 'the proxy is now honest about this: a failed v4 /search answers XML Error at a failure status instead of an empty 200. Read the reason in the body; mptvseries-api check confirms the credentials.' }
else { Add-Result FAIL "GetSeries.php (no apikey segment) finds '$SearchTerm'" 'HTTP 200 + >=1 seriesid node' ("HTTP $($r.Status), $ids seriesid") "x-mptvseries-api-upstream says '$searchHeader': hits=0 published=0 is a genuine zero-hit answer (try another -SearchTerm); hits>0 published=0 means the records carried ids that do not int-parse; a 4xx status means upstream itself refused and the body names why. No log file needed." }

if ($ids -ge 1) {
    $r = Invoke-CurlExe -Method GET -Url "$Base/api/GetSeries.php?seriesname=breaking&language=en"
    $ids2 = Xml-Count (Read-Xml $Body) '//seriesid'
    if ($r.Status -eq 200 -and $ids2 -ge 1) { Add-Result PASS "prefix search 'breaking' also returns records" 'HTTP 200 + >=1 seriesid node' ("HTTP $($r.Status), $ids2 seriesid") }
    else { Add-Result FAIL "prefix search 'breaking' also returns records" 'HTTP 200 + >=1 seriesid node' ("HTTP $($r.Status), $ids2 seriesid") 'v4 /search is prefix tolerant; zero hits here usually means upstream auth failed, not the query' }

    # GetSeries.cs:73 does `group candidate by (int)candidate.Series[cID]` - one non-int id throws and the
    # whole search dies. Ask .NET to parse every value, exactly as the plugin would.
    $badIds = 0
    foreach ($n in $searchDoc.SelectNodes('//seriesid')) { $v = 0; if (-not [int]::TryParse($n.InnerText, [ref]$v) -or $v -eq 0) { $badIds++ } }
    if ($badIds -eq 0) { Add-Result PASS 'every seriesid int-parses' "all $ids numeric and non-zero" "$ids ids OK" }
    else { Add-Result FAIL 'every seriesid int-parses' 'all numeric and non-zero' "$badIds malformed" 'GetSeries.cs groups by (int)seriesid: one unparseable id throws and the whole search dies' }

    $names = Xml-Count $searchDoc '//SeriesName'; $langs = Xml-Count $searchDoc '//language'
    if ($names -ge $ids -and $langs -ge $ids) { Add-Result PASS 'each search record carries SeriesName and language' (">= seriesid count ({0})" -f $ids) ("SeriesName {0}, language {1}" -f $names, $langs) }
    else { Add-Result FAIL 'each search record carries SeriesName and language' (">= seriesid count ({0})" -f $ids) ("SeriesName {0}, language {1}" -f $names, $langs) 'language drives the plugin''s user-language weighting; a missing name means nothing for its Levenshtein match to compare against' }
} else {
    # Three checks read this document. All three must be reported, or a failed search silently removes two
    # results from the total and the report looks like a shorter harness instead of a broken endpoint (trap 99).
    Add-Result SKIP "prefix search 'breaking' also returns records" 'HTTP 200 + >=1 seriesid node' 'no records' 'GetSeries.php returned nothing usable (above)'
    Add-Result SKIP 'every seriesid int-parses' 'see getseries.xml' 'no records' 'the search above returned nothing'
    Add-Result SKIP 'each search record carries SeriesName and language' '>= seriesid count' 'no records' 'GetSeries.php returned nothing usable (above)'
}

# --------------------------------------------------------------------- step 7 the core endpoint: series bundle zip
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/series/$Series/all/en.zip"
$bundlePath = Join-Path $Work ("{0}-en.zip" -f $Series)
if ($r.Status -eq 200) { Save-Body $bundlePath }
$bundleSize = 0; if (Test-Path -LiteralPath $bundlePath) { $bundleSize = (Get-Item -LiteralPath $bundlePath).Length }
if ($r.Status -eq 200 -and $bundleSize -gt 0) { Add-Result PASS "series bundle downloads ($Series en)" 'HTTP 200 + application/zip, non-empty body' ("HTTP {0}, {1} bytes, {2}" -f $r.Status, $bundleSize, (Get-ContentType)) }
else { Add-Result FAIL "series bundle downloads ($Series en)" 'HTTP 200 + application/zip, non-empty body' ("HTTP {0}, {1} bytes" -f $r.Status, $bundleSize) 'this is the endpoint MP-TVSeries lives on; nothing downstream can work without it. HTTP 401 means the .env credentials (guide step 11''s note).' }

$zip = Open-Zip $bundlePath
$entries = Zip-Entries $zip
foreach ($want in @('en.xml', 'banners.xml', 'actors.xml')) {
    if ($entries -contains $want) { Add-Result PASS "zip entry named exactly $want" 'present (the plugin looks it up verbatim)' 'present' }
    else { Add-Result FAIL "zip entry named exactly $want" 'present (the plugin looks it up verbatim)' ("absent; entries: " + ($entries -join ' ')) 'OnlineAPI.cs caches and re-reads entries by exact name - a differently-named entry is "no data" to the plugin' }
}
$extra = @($entries | Where-Object { $_ -notin @('en.xml', 'banners.xml', 'actors.xml') })
if ($extra.Count -gt 0) { Add-Result WARN 'bundle holds only the three entries the plugin expects' 'en.xml banners.xml actors.xml' ('extra: ' + ($extra -join ' ')) 'extras are tolerated (a non-en bundle carries en.xml/banners_en.xml too) but worth knowing about' }

if ($null -ne $zip) {
    # 7(a) the declaration, tested the way the plugin fails without it.
    $enPath = Join-Path $Work 'en.xml'
    [void](Zip-WriteEntry $zip 'en.xml' $enPath)
    $decl = Test-Declaration $enPath
    if ($decl.Ok) { Add-Result PASS "en.xml carries the XML declaration (root resolves as $($decl.Root))" 'declaration present, FirstChild.NextSibling is the root' "root = $($decl.Root)" }
    else { Add-Result FAIL 'en.xml carries the XML declaration' 'declaration present, FirstChild.NextSibling is the root' $decl.Why 'without it doc.FirstChild.NextSibling is null (OnlineAPI.cs:503-504) and every response parses as nothing - silent, total failure' }

    $enDoc = Read-Xml $enPath
    $firstChildName = ''
    if ($enDoc) { $fc = $enDoc.DocumentElement.FirstChild; if ($fc) { $firstChildName = $fc.Name } }
    if ($enDoc -and $enDoc.DocumentElement.Name -eq 'Data' -and $firstChildName -eq 'Series') { Add-Result PASS 'Data root with Series as first child' '/Data, first child Series' 'root Data, first child Series' }
    else { Add-Result FAIL 'Data root with Series as first child' '/Data, first child Series' ("root {0}, first child {1}" -f $enDoc.DocumentElement.Name, $firstChildName) 'UpdateSeries.cs:124 maps only the FIRST return item into DBOnlineSeries ("first return item SHOULD ALWAYS be the series")' }

    $episodes = Xml-Count $enDoc '//Episode'; $seasons = Xml-Count $enDoc '//SeasonNumber'; $epNums = Xml-Count $enDoc '//EpisodeNumber'
    if ($episodes -ge 1 -and $seasons -eq $episodes -and $epNums -eq $episodes) { Add-Result PASS 'every episode carries SeasonNumber and EpisodeNumber' ("= episode count ({0})" -f $episodes) ("Episode {0}, SeasonNumber {1}, EpisodeNumber {2}" -f $episodes, $seasons, $epNums) }
    else { Add-Result FAIL 'every episode carries SeasonNumber and EpisodeNumber' '= episode count' ("Episode {0}, SeasonNumber {1}, EpisodeNumber {2}" -f $episodes, $seasons, $epNums) 'the dynamic-column path (DBOnlineEpisode.cs:108-119) needs both; a missing one becomes an ad-hoc column and the episode is misfiled or dropped' }

    # banners.xml: several nodes are dereferenced UNGUARDED by the plugin, so they must exist even when empty.
    $banPath = Join-Path $Work 'banners.xml'
    [void](Zip-WriteEntry $zip 'banners.xml' $banPath)
    $banDoc = Read-Xml $banPath
    $banners = Xml-Count $banDoc '//Banner'; $paths = Xml-Count $banDoc '//BannerPath'
    $ratings = Xml-Count $banDoc '//Rating'; $ratingCount = Xml-Count $banDoc '//RatingCount'
    $bannerTypes = @(if ($banDoc) { $banDoc.SelectNodes('//Banner') | Where-Object { $_.HasAttribute('BannerType') } }).Count

    if ($banners -ge 1 -and $paths -ge $banners) { Add-Result PASS 'banners.xml: BannerPath on every banner row' (">= banner count ({0})" -f $banners) ("Banner {0}, BannerPath {1}" -f $banners, $paths) }
    else { Add-Result FAIL 'banners.xml: BannerPath on every banner row' '>= banner count' ("Banner {0}, BannerPath {1}" -f $banners, $paths) 'GetBanner.cs reads BannerPath with no null check for series/poster/season banners - a missing node throws rather than skipping. 0 banners means no artwork for this series at all.' }
    if ($ratings -ge 1 -and $ratingCount -ge $banners) { Add-Result PASS 'banners.xml: Rating and RatingCount nodes exist (empty is fine)' (">= banner count ({0})" -f $banners) ("Rating {0}, RatingCount {1}" -f $ratings, $ratingCount) }
    else { Add-Result FAIL 'banners.xml: Rating and RatingCount nodes exist (empty is fine)' '>= banner count' ("Rating {0}, RatingCount {1}" -f $ratings, $ratingCount) "SelectSingleNode('Rating').InnerText is called with no null-node check (GetBanner.cs:158-165): an empty value is OK, a missing node throws" }
    if ($bannerTypes -ge 1) { Add-Result PASS 'banners.xml: BannerType attribute present' '>=1 Banner carrying BannerType (XPath filters on it)' $bannerTypes }
    else { Add-Result FAIL 'banners.xml: BannerType attribute present' '>=1 Banner carrying BannerType' 0 "GetBanner.cs selects Banner[BannerType='series'] - without the attribute every banner is invisible" }

    # -------------------------------------------------- H1/H2/H3: the season bucket, checked per row
    # Added 2026-11-01. Nothing above exercised the plugin's season path (GetBanner.cs:207 select,
    # :214 unguarded <Season>, :337-338 RemoveAll(seasonwide), :489 skip-unmatched SeasonIndex): a
    # banners.xml with ZERO season rows passed every earlier check, which is the production symptom.
    # Named by TITLE, not by number: Add-Result takes T{0:D2} from $script:seq, so an id belongs to a
    # run (which WARN/FAIL arms fired before it) rather than to the code. These three shift every
    # later id; CURL_TESTING.md and docs/route-map.md cite them by title.
    # XPath with [@BannerType='...'] is the plugin's own predicate - attribute semantics, deliberately.
    $seriesRows = @(if ($banDoc) { $banDoc.SelectNodes("/Banners/Banner[@BannerType='series']") }).Count
    $posterRows = @(if ($banDoc) { $banDoc.SelectNodes("/Banners/Banner[@BannerType='poster']") }).Count
    $seasonNodes = @(if ($banDoc) { $banDoc.SelectNodes("/Banners/Banner[@BannerType='season']") })
    $fanartRows = @(if ($banDoc) { $banDoc.SelectNodes("/Banners/Banner[@BannerType='fanart']") }).Count
    $seasonRows = $seasonNodes.Count

    # H1. GetBanner.cs selects each bucket by the BannerType ATTRIBUTE: :139 series, :178 poster,
    # :207 season, :523 fanart. An empty bucket is invisible artwork, not an error response.
    if ($seriesRows -ge 1 -and $posterRows -ge 1 -and $seasonRows -ge 1 -and $fanartRows -ge 1) {
        Add-Result PASS 'banners.xml: every BannerType bucket the plugin reads has rows' 'series>=1 poster>=1 season>=1 fanart>=1' ("series {0}, poster {1}, season {2}, fanart {3}" -f $seriesRows, $posterRows, $seasonRows, $fanartRows)
    } else {
        Add-Result FAIL 'banners.xml: every BannerType bucket the plugin reads has rows' 'series>=1 poster>=1 season>=1 fanart>=1' ("series {0}, poster {1}, season {2}, fanart {3}" -f $seriesRows, $posterRows, $seasonRows, $fanartRows) "GetBanner.cs selects Banner[BannerType='series'|'poster'|'season'|'fanart'] (:139,:178,:207,:523): an empty bucket is silent missing artwork, not an error. season=0 is the observed production defect - season posters never reach the plugin at all."
    }

    # H2. <Season> must be a digit AND match a <SeasonNumber> en.xml actually published. Membership is the
    # SOLE criterion (decision 2026-11-02): our own en.xml publishes <SeasonNumber>0</SeasonNumber> for
    # episodes (series.py:320), so forbidding 0 here while publishing it there is one rule living twice with
    # two answers (trap 110). A RESOLVED 0 is legal artwork - specials exist, and the plugin keys its season
    # gallery on whatever number en.xml published.
    # GetBanner.cs:489 skips a season poster whose SeasonIndex matches no local season; :236-237 build the
    # per-season cap list out of these very <Season> values and :340-354 apply the limit, so an UNRESOLVED
    # number is the defect that stays fatal. The skip precedes DownloadBanner (:489 vs :494), so an unmatched
    # number is artwork that never arrives.
    # Asserted PER ROW: totals can look right while a season blanks.
    $enSeasonNodes = @(if ($enDoc) { $enDoc.SelectNodes('//SeasonNumber') })
    $enSeasonNumbers = @($enSeasonNodes | ForEach-Object { $_.InnerText.Trim() } | Where-Object { $_ -ne '' } | Sort-Object -Unique)
    $seasonValues = @($seasonNodes | ForEach-Object { $n = $_.SelectSingleNode('Season'); if ($n) { $n.InnerText.Trim() } } | Where-Object { $_ -ne '' } | Sort-Object -Unique)
    $unusable = New-Object System.Collections.Generic.List[string]
    $matched = 0
    foreach ($row in $seasonNodes) {
        $rowIdNode = $row.SelectSingleNode('id'); $rowId = if ($rowIdNode) { $rowIdNode.InnerText } else { '(no id)' }
        $seasonNode = $row.SelectSingleNode('Season')
        if ($null -eq $seasonNode) { $unusable.Add("row $rowId has no <Season> node"); continue }
        $value = $seasonNode.InnerText.Trim()
        if ($value -notmatch '^[0-9]+$') { $unusable.Add("row $rowId '$value' non-numeric"); continue }
        if ($enSeasonNumbers -contains $value) { $matched++ } else { $unusable.Add("row $rowId '$value' matches no en.xml <SeasonNumber>") }
    }
    if ($seasonRows -ge 1 -and $unusable.Count -eq 0) {
        Add-Result PASS 'banners.xml: every season <Season> is a local season number' "all $seasonRows rows resolve to an en.xml SeasonNumber" ("season rows $seasonRows, matched $matched, distinct <Season> {$(($seasonValues -join ' '))}, en.xml SeasonNumbers {$(($enSeasonNumbers -join ' '))}")
    } else {
        Add-Result FAIL 'banners.xml: every season <Season> is a local season number' "all $seasonRows rows resolve to an en.xml SeasonNumber" ("season rows $seasonRows, matched $matched, distinct <Season> {$(($seasonValues -join ' '))}" + $(if ($unusable.Count) { ", unusable: " + ($unusable -join '; ') } else { '' })) "GetBanner.cs:489 'if (!localSeasons.Any(s => s[DBSeason.cIndex] == seasonPoster.SeasonIndex)) continue;' skips the row BEFORE DownloadBanner at :494, so an unmatched Season is artwork that never arrives, and :214 reads <Season> with no null check. A RESOLVED 0 is legal (specials - our own en.xml publishes SeasonNumber 0); what this arm catches is an UNRESOLVED number, the defect F3's drop-guard exists to prevent."
    }

    # H3. BannerType2='seasonwide' in the season bucket is a guaranteed discard:
    # GetBanner.cs:337-338 RemoveAll(p => p.Style == ArtworkStyles.seasonwide) ('we dont support season
    # widebanners') runs BEFORE the per-season cap at :340-354. -ieq because Enum.Parse ignores case.
    $seasonwide = @($seasonNodes | Where-Object { (Xml-Text $_ 'BannerType2') -ieq 'seasonwide' }).Count
    if ($seasonwide -eq 0) {
        Add-Result PASS "banners.xml: no season row carries BannerType2='seasonwide'" '0 (the plugin deletes them outright)' "0 of $seasonRows season rows"
    } else {
        Add-Result FAIL "banners.xml: no season row carries BannerType2='seasonwide'" '0 (the plugin deletes them outright)' "$seasonwide of $seasonRows season rows" "GetBanner.cs:337-338 RemoveAll(p => p.Style == ArtworkStyles.seasonwide) - comment 'we dont support season widebanners' - runs inside doWork() (:246-371), before DownloadBanners (:373) can request any image, so such a row is deleted at parse time and never fetched. Deriving the style from aspect ratio alone produces exactly this value for a 758x140 banner."
    }

    $actPath = Join-Path $Work 'actors.xml'
    [void](Zip-WriteEntry $zip 'actors.xml' $actPath)
    $actDoc = Read-Xml $actPath
    $actors = Xml-Count $actDoc '//Actor'
    if ($actDoc -and $actDoc.DocumentElement.Name -eq 'Actors') { Add-Result PASS 'actors.xml has an Actors root' ("<Actors> root present (rows: {0})" -f $actors) ("root present, $actors Actor rows") }
    else { Add-Result FAIL 'actors.xml has an Actors root' '<Actors> root present' 'no Actors root' 'GetActors.cs iterates the root; zero Actor rows is fine (ENABLE_ACTORS), a missing root is not' }
    $zip.Dispose()
} else {
    Add-Result SKIP 'en.xml carries the XML declaration' 'see bundle' 'no zip to open' 'the series bundle fetch above failed'
    # The three season checks read banners.xml and en.xml from that same bundle. Skipping them, rather
    # than not running them, keeps the check count stable (trap 99).
    Add-Result SKIP 'banners.xml: every BannerType bucket the plugin reads has rows' 'series>=1 poster>=1 season>=1 fanart>=1' 'no zip to open' 'the series bundle fetch above failed'
    Add-Result SKIP 'banners.xml: every season <Season> is a local season number' 'season rows resolve to an en.xml SeasonNumber' 'no zip to open' 'the series bundle fetch above failed'
    Add-Result SKIP "banners.xml: no season row carries BannerType2='seasonwide'" '0 seasonwide rows' 'no zip to open' 'the series bundle fetch above failed'
}

# A non-English bundle must carry the requested language's own file, not just en.xml.
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/series/$Series/all/$AltLanguage.zip"
$altPath = Join-Path $Work ("{0}-{1}.zip" -f $Series, $AltLanguage)
if ($r.Status -eq 200) { Save-Body $altPath }
$altZip = Open-Zip $altPath; $altEntries = Zip-Entries $altZip; if ($altZip) { $altZip.Dispose() }
if ($altEntries -contains "$AltLanguage.xml") { Add-Result PASS "$AltLanguage bundle carries $AltLanguage.xml (not just en.xml)" ("HTTP 200 + {0}.xml entry" -f $AltLanguage) ('entries: ' + ($altEntries -join ' ')) }
else { Add-Result FAIL "$AltLanguage bundle carries $AltLanguage.xml (not just en.xml)" ("HTTP 200 + {0}.xml entry" -f $AltLanguage) ("HTTP {0}, entries: {1}" -f $r.Status, ($altEntries -join ' ')) 'the cache path is Cache/{seriesId}/{lang}/{entry}: a zip holding only en.xml silently serves English as ' + $AltLanguage }

# --------------------------------------------------------------------- step 8 updates zips and the XML fallback
foreach ($wtype in @('day', 'week', 'month', 'all')) {
    $r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/updates/updates_$wtype.zip"
    $uzipPath = Join-Path $Work "updates_$wtype.zip"
    if ($r.Status -eq 200) { Save-Body $uzipPath } elseif (Test-Path -LiteralPath $uzipPath) { Remove-Item -LiteralPath $uzipPath -Force }
    $uzip = Open-Zip $uzipPath; $uentries = Zip-Entries $uzip
    # series=/episodes=/banners=/empty=/degraded=[..] read off the response itself: "this window was quiet" and
    # "we could not ask" are different facts, and only one of them is a defect.
    $upstreamHeader = Get-Header -Name 'x-mptvseries-api-upstream' -Path $r.HeaderFile
    $degraded = ''
    if ($upstreamHeader -match 'degraded=\[([^\]]*)\]') { $degraded = $matches[1] }
    if ($upstreamHeader -and $degraded -and $degraded -ne '-') {
        Add-Result WARN "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" 'degraded=[-] on a healthy run' ("degraded=[$degraded]") 'the proxy lost part of this answer and said so; correct behaviour, but banners_in_updates is opt-in, so read it before concluding the feed is complete'
    } elseif ($upstreamHeader -match ('^endpoint=updates type=' + [regex]::Escape($wtype) + ' series=\d+ episodes=\d+ banners=\d+ empty=[01] degraded=\[-]( since=\d+ lookback_days=\d+ clamped=[01])?$')) {
        Add-Result PASS "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" 'degraded=[-] on a healthy run' $upstreamHeader
    } elseif ($upstreamHeader) {
        # Presence is not health. Measured 2026-10-27: `updates_all` answered HTTP 400 and this branch scored the
        # header `endpoint=request failed=400` as PASS, because it only asked whether a header existed (T57).
        # A healthy updates answer has a shape, so assert the shape.
        Add-Result FAIL "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" 'degraded=[-] on a healthy run' $upstreamHeader 'this is not a healthy updates header: the healthy shape is "endpoint=updates type=' + $wtype + ' series=... episodes=... banners=... empty=0|1 degraded=[-] since=... lookback_days=... clamped=0|1". A header reading endpoint=request failed=<status> reason=... means the endpoint itself failed; the reason is in the XML body.'
    } else {
        Add-Result FAIL "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" 'header x-mptvseries-api-upstream with series=/episodes=/empty=/degraded=[..]' 'no such header' 'without it an empty update window is again only explainable from the server log'
    }

    if ($uentries -contains "updates_$wtype.xml") { Add-Result PASS "updates_$wtype.zip holds an entry named updates_$wtype.xml" ("entry exactly 'updates_$wtype.xml'") ($uentries -join ' ') }
    elseif ($r.Status -eq 200) { Add-Result FAIL "updates_$wtype.zip holds an entry named updates_$wtype.xml" ("entry exactly 'updates_$wtype.xml'") ("HTTP 200 but entries: " + ($uentries -join ' ')) 'the entry name IS the lookup key (OnlineAPI.cs:457,468-471) and the plugin''s own cache file name; "updates.xml" returns null and it falls back to .xml mid-run' }
    else { Add-Result FAIL "updates_$wtype.zip endpoint answers" 'HTTP 200 + application/zip' ("HTTP {0}: {1}" -f $r.Status, (Get-ContentType)) 'all four windows (day|week|month|all) are accepted by OnlineAPI.cs UpdateType; a 404 means only one suffix or one window is registered' }

    if ($null -ne $uzip) {
        $uxmlPath = Join-Path $Work "updates_$wtype.xml"
        [void](Zip-WriteEntry $uzip "updates_$wtype.xml" $uxmlPath)
        $uzDoc = Read-Xml $uxmlPath
        $seriesRows = Xml-Count $uzDoc '//Series'
        $episodeRows = Xml-Count $uzDoc '//Episode'
        $completeRows = @(if ($uzDoc) { $uzDoc.SelectNodes('//Series') | Where-Object { $_.SelectSingleNode('id') -and $_.SelectSingleNode('time') } }).Count

        # The header must describe the bytes actually served. Counts from a different collection than the one
        # returned are the same defect class as a languages header whose rows= disagrees with the document.
        $hdrSeries = Get-HeaderInt -Header $upstreamHeader -Key 'series'
        $hdrEpisodes = Get-HeaderInt -Header $upstreamHeader -Key 'episodes'
        if ([string]::IsNullOrEmpty($hdrSeries) -or [string]::IsNullOrEmpty($hdrEpisodes)) {
            Add-Result FAIL "updates_$wtype header counts match the served document" 'header series=/episodes= == Series/Episode counts' ("no numeric series=/episodes= in '$upstreamHeader'") 'the counts are what make a quiet window distinguishable from a failed fetch; a header without them cannot make that claim'
        } elseif ($hdrSeries -eq "$seriesRows" -and $hdrEpisodes -eq "$episodeRows") {
            Add-Result PASS "updates_$wtype header counts match the served document" 'header series=/episodes= == Series/Episode counts' ("header series=$hdrSeries episodes=$hdrEpisodes vs body Series $seriesRows Episode $episodeRows")
        } else {
            Add-Result FAIL "updates_$wtype header counts match the served document" 'header series=/episodes= == Series/Episode counts' ("header series=$hdrSeries episodes=$hdrEpisodes vs body Series $seriesRows Episode $episodeRows") 'the header and the zip entry must be two views of one collection; if they disagree, empty=0 no longer means this document has records in it'
        }
        $stamp = ''
        if ($uzDoc -and $uzDoc.DocumentElement.HasAttribute('time')) { $stamp = $uzDoc.DocumentElement.GetAttribute('time') }
        if ($seriesRows -eq 0) { Add-Result WARN "updates_$wtype records carry id and time" 'each Series row has id + time' ("no Series rows in this window; header " + $upstreamHeader) 'x-mptvseries-api-upstream decides which of the two it is: empty=1 with no failure status is a genuinely quiet window; a 502 XML Error instead of this 200 means the v4 /updates fetch failed, which used to hide here as an empty window. degraded=[artwork_updates] means the banner half alone was lost.' }
        elseif ($completeRows -ge $seriesRows) { Add-Result PASS "updates_$wtype records carry id and time" (">= Series rows ({0})" -f $seriesRows) ("Series {0}, complete {1}" -f $seriesRows, $completeRows) }
        else { Add-Result FAIL "updates_$wtype records carry id and time" (">= Series rows ({0})" -f $seriesRows) ("Series {0}, complete {1}" -f $seriesRows, $completeRows) 'GetUpdates.cs:145 does Dictionary.Add(id, time) with no try/catch: a row missing id throws and the whole update pass aborts' }
        if ($stamp -match '^\d{9,12}$') { Add-Result PASS "updates_$wtype.zip XML carries Data time attribute" 'time = epoch seconds' $stamp }
        else { Add-Result FAIL "updates_$wtype.zip XML carries Data time attribute" 'time = epoch seconds' "'$stamp'" 'the plugin reads updates.Attributes["time"].Value with no null check; absent or non-numeric crashes the update pass' }
        $uzip.Dispose()
    } else {
        # All three read the zip entry, so all three must be reported when it is absent. Otherwise a failing
        # endpoint silently removes checks from the total and the report reads as a shorter harness instead of
        # a broken endpoint (trap 99): the 2026-10-27 run totalled 81 healthy and 75 once updates_all 400'd.
        Add-Result SKIP "updates_$wtype header counts match the served document" 'header series=/episodes= == Series/Episode counts' 'no zip entry to read' "updates_$wtype.zip was not served (above)"
        Add-Result SKIP "updates_$wtype records carry id and time" 'each Series row has id + time' 'no zip entry to read' "updates_$wtype.zip was not served (above)"
        Add-Result SKIP "updates_$wtype.zip XML carries Data time attribute" 'time = epoch seconds' 'no zip entry to read' "updates_$wtype.zip was not served (above)"
    }

    # The XML fallback path: the plugin takes this road whenever the zip path fails.
    $r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/updates/updates_$wtype.xml"
    $xdoc = Read-Xml $Body
    $stamp2 = ''
    if ($xdoc -and $xdoc.DocumentElement.Name -eq 'Data' -and $xdoc.DocumentElement.HasAttribute('time')) { $stamp2 = $xdoc.DocumentElement.GetAttribute('time') }
    if ($r.Status -eq 200 -and $stamp2 -match '^\d{9,12}$') { Add-Result PASS "updates_$wtype.xml fallback answers XML with a time attribute" 'HTTP 200 + <Data time="epoch">' ("root Data, time={0}" -f $stamp2) }
    else { Add-Result FAIL "updates_$wtype.xml fallback answers XML with a time attribute" 'HTTP 200 + parseable XML <Data time="epoch">' ("HTTP {0}, {1}: {2}" -f $r.Status, (Get-ContentType), (Get-Preview $Body)) 'the plugin uses this path whenever the zip path fails; a JSON {"detail":"Not Found"} here means the .xml route is not registered for this window' }
}

# --------------------------------------------------------------------- step 9 banner re-hosting
$banner = ''
if (Test-Path -LiteralPath (Join-Path $Work 'banners.xml')) {
    $banDoc = Read-Xml (Join-Path $Work 'banners.xml')
    $banner = Xml-Text $banDoc '//BannerPath'
}
if (-not $banner) {
    Add-Result SKIP 'banner fetched through {mirrorpath}//banners/ (double-slash shape)' 'see banners.xml' 'no BannerPath to fetch' 'banners.xml had no usable path (check step 7)'
} else {
    # Plugin's exact shape: mirrorpath + '/' then AppendAPI adds another '/', so this is //banners/.
    $r = Invoke-CurlExe -Method GET -Url "$Base//banners/$banner"
    $imgPath = Join-Path $Work 'banner.bin'
    if ($r.Status -eq 200) { Save-Body $imgPath }
    $size = 0; if (Test-Path -LiteralPath $imgPath) { $size = (Get-Item -LiteralPath $imgPath).Length }

    if ($r.Status -ge 300 -and $r.Status -lt 400) {
        Add-Result FAIL 'artwork is re-hosted, not redirected to TheTVDB' 'HTTP 200 with no 3xx' ("HTTP {0} Location: {1}" -f $r.Status, (Get-Header 'Location' $Hdrs)) 'artwork must come from the proxy (re-hosted, never redirected); a redirect breaks the plugin''s plain GET and hands it artworks.thetvdb.com. curl.exe was run without -L so this is the real status.'
    } elseif ($r.Status -eq 200 -and $size -gt 0) { Add-Result PASS 'banner fetched through {mirrorpath}//banners/ (double-slash shape)' 'HTTP 200, non-empty body' ("HTTP {0}, {1} bytes, {2}" -f $r.Status, $size, (Get-ContentType)) }
    else { Add-Result FAIL 'banner fetched through {mirrorpath}//banners/ (double-slash shape)' 'HTTP 200, non-empty body' ("HTTP {0}, {1} bytes" -f $r.Status, $size) "check the proxy log for 'artwork fetch failed' - a 502 means the origin URL built from BannerPath is wrong" }

    $ctype = Get-ContentType
    if ($ctype -match '^image/') { Add-Result PASS 'banner Content-Type is image/*' 'image/jpeg, image/png ...' $ctype }
    else { Add-Result FAIL 'banner Content-Type is image/*' 'image/...' $ctype 'an HTML or text body here means the proxy served an error page with a success code - the plugin saves it as .jpg and never notices' }

    # The bytes themselves: content-type can lie, magic bytes cannot.
    if ($size -gt 3) {
        $bytes = [System.IO.File]::ReadAllBytes($imgPath)
        $isImage = ($bytes[0] -eq 0xFF -and $bytes[1] -eq 0xD8) -or ($bytes[0] -eq 0x89 -and $bytes[1] -eq 0x50) -or ($bytes[0] -eq 0x47 -and $bytes[1] -eq 0x49)
        if ($isImage) { Add-Result PASS 'downloaded bytes really are an image (magic bytes)' 'JPEG/PNG/GIF magic in the first bytes' ("{0} + matching magic" -f $ctype) }
        else { Add-Result FAIL 'downloaded bytes really are an image (magic bytes)' 'JPEG/PNG/GIF magic in the first bytes' ("first bytes: {0}" -f (($bytes[0..7] | ForEach-Object { $_.ToString('x2') }) -join ' ')) "content-type said $ctype but the payload is not an image - a 200-shaped failure" }
    }

    # HEAD must work (the plugin's image downloader and every 'is it still there' probe use it).
    # Do NOT truncate this response or scrape the status line: an earlier version read HTTP/1.1 200 OK with
    # -replace '^\D*(\d{3})', which matched at the SPACE before 200 and produced 'HTTP/1.1200' -> a hard crash.
    # The status comes from curl's own -w %{http_code}, through the same helper every other call uses.
    $head = Invoke-CurlExe -Method HEAD -Url "$Base//banners/$banner"
    $hcode = $head.Status
    $htype = Get-ContentType
    if ($hcode -eq 200 -and $htype -match '^image/') { Add-Result PASS 'HEAD on the banner URL answers 200 + Content-Type' 'HTTP 200 + image/*' ("HTTP {0}, {1}" -f $hcode, $htype) }
    else { Add-Result FAIL 'HEAD on the banner URL answers 200 + Content-Type' 'HTTP 200 + image/*' ("HTTP {0}, {1}" -f $hcode, $htype) '/banners/{path} is registered for GET and HEAD; a 405 means HEAD was dropped from the route''s method list. A missing Content-Type usually means the header block was truncated by a pipe rather than that the server omitted it.' }

    if (Select-String -LiteralPath $Hdrs -Pattern 'artworks\.thetvdb\.com' -Quiet) { Add-Result FAIL 'no upstream artwork host in the response headers' 'no artworks.thetvdb.com anywhere in the headers' "found in $Hdrs" 'artwork is re-hosted by design; leaking the origin host defeats that and the plugin follows it' }
    else { Add-Result PASS 'no upstream artwork host in the response headers' 'no artworks.thetvdb.com anywhere in the headers' 'clean' }
}

# --------------------------------------------------------------------- step 10 ratings / favourites: graceful no-ops
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/User_Rating.php?accountid=1&itemtype=series&itemid=$Series&rating=8"
$okDoc = Read-Xml $Body
if ($r.Status -eq 200 -and (Xml-Text $okDoc '//Status') -eq 'OK') { Add-Result PASS 'User_Rating.php is a graceful no-op' 'HTTP 200 + <Data><Status>OK</Status></Data>' "HTTP $($r.Status), Status OK" }
else { Add-Result FAIL 'User_Rating.php is a graceful no-op' 'HTTP 200 + <Status>OK</Status>' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'v4 has no ratings endpoint at all; the stub exists so the plugin logs nothing alarming and continues' }

$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/GetRatingsForUser.php?apikey=$Key&accountid=1&seriesid=$Series"
$errDoc = Read-Xml $Body
if ($r.Status -eq 200 -and (Xml-Count $errDoc '//Error') -ge 1) { Add-Result PASS 'GetRatingsForUser.php answers 200 with an Error node (not 404/502)' 'HTTP 200 + <Data><Error>...</Error></Data>' ("HTTP $($r.Status), Error node: " + (Xml-Text $errDoc '//Error')) }
else { Add-Result FAIL 'GetRatingsForUser.php answers 200 with an Error node (not 404/502)' 'HTTP 200 + <Error>' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'GetUserRatings.cs:113-117 treats /Data/Error as an expected outcome (log one line, return). A 404 or 502 sends the plugin down its retry/fallback path instead' }

$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/User_Favorites.php?accountid=1"
$favDoc = Read-Xml $Body
if ($r.Status -eq 200 -and $favDoc -and $favDoc.DocumentElement.Name -eq 'Data') { Add-Result PASS 'User_Favorites.php returns an empty list document' 'HTTP 200 + <Data/>' ("HTTP $($r.Status), root Data") }
else { Add-Result FAIL 'User_Favorites.php returns an empty list document' 'HTTP 200 + <Data/>' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'GetUserFavourites.cs iterates <Series> children of the root; a body that is not <Data> throws' }

# --------------------------------------------------------------------- step 11 failure translation (honest status codes)
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/series/$BadSeries/all/en.zip"
$failDoc = Read-Xml $Body
if ($r.Status -eq 404 -and (Xml-Count $failDoc '//Error') -ge 1) { Add-Result PASS 'unknown series -> HTTP 404 with an XML Error body' 'HTTP 404 + XML <Error> document' ('HTTP 404, ' + (Xml-Text $failDoc '//Error')) }
elseif ($r.Status -eq 401) { Add-Result WARN 'unknown series -> HTTP 404 with an XML Error body' 'HTTP 404 + XML <Error> document' 'HTTP 401' "a 401 here is the proxy's own v4 login failing, not this endpoint being wrong: fix .env via 'mptvseries-api check' and re-run (guide step 11 says exactly this)" '' }
else { Add-Result FAIL 'unknown series -> HTTP 404 with an XML Error body' 'HTTP 404 + XML <Error> document' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'a failure must never arrive as a 200 carrying an error page - that is how curl says "it worked" while the plugin reads garbage' }

$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/no-such-endpoint.xml"
if ($r.Status -ne 404) { Add-Result FAIL 'unknown endpoint -> HTTP 404' 'HTTP 404' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'an unregistered .xml path must not be answered 200' }
else {
    $errXml = Read-Xml $Body
    if ($errXml) { Add-Result PASS 'unknown endpoint -> HTTP 404 with an XML body' 'HTTP 404 + XML body' 'HTTP 404, XML' }
    else { Add-Result FAIL 'unknown endpoint -> HTTP 404 with an XML body' 'HTTP 404 + XML body (not JSON)' ("HTTP 404, non-XML body: " + (Get-Preview $Body)) 'the status is honest but the body is FastAPI''s default JSON, and XmlDocument.Load (OnlineAPI.cs:482-506) throws on it. Guide step 11 promises "errors arrive as XML"; the router default handler is what answers an unmatched path and must build XML instead.' 'MEASURED DEFECT in 0.1.4, fixed in 0.1.5 - if you see this on >=0.1.5 the fix regressed' }
}

# A MALFORMED probe URL is the same class of failure and the one people actually hit: updates/week.xml
# (missing the 'updates_' prefix) matches no route. In 0.1.4 it answered JSON, which reads as "this proxy
# has no such route" in a language neither the plugin nor the operator can use.
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/updates/week.xml"
$malformed = Read-Xml $Body
if ($r.Status -eq 404 -and (Xml-Count $malformed '//Error') -ge 1) {
    Add-Result PASS 'malformed updates URL -> 404 XML naming the routed path' 'HTTP 404 + <Error> quoting /updates/week.xml' ('HTTP 404, ' + (Xml-Text $malformed '//Error')) 'the real cause of the reported updates/week.xml 404: a probe URL missing the updates_ prefix, not a missing route'
} else {
    Add-Result FAIL 'malformed updates URL -> 404 XML naming the routed path' 'HTTP 404 + <Error> quoting /updates/week.xml' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'check /debug/routes for /updates/updates_{update_type}.xml before concluding the route is missing'
}

# A MATCHED route rejecting a bad path parameter stays FastAPI-shaped (422 JSON) and is NOT covered by step
# 11's "errors arrive as XML" promise. Pinned so the shape is documented rather than discovered: if it ever
# becomes a 500, or starts answering XML pretending to be the v1 surface, that is a change worth noticing.
$r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/series/not-an-int/all/en.zip"
if ($r.Status -eq 422 -and -not (Read-Xml $Body)) {
    Add-Result WARN 'bad path parameter -> HTTP 422 JSON (matched route, not an unmatched path)' 'documented behaviour: FastAPI validation error' ('HTTP 422: ' + (Get-Preview $Body)) 'the plugin would also throw on this body; it only reaches it when a series id is not numeric. Guide step 11 covers UNMATCHED paths (XML), not this.'
} else {
    Add-Result FAIL 'bad path parameter -> HTTP 422 JSON (matched route, not an unmatched path)' 'documented behaviour: FastAPI validation error' ("HTTP {0}: {1}" -f $r.Status, (Get-Preview $Body)) 'this shape changed from the one measured on 0.1.4/0.1.5 - find out which before trusting step 11''s XML promise'
}

# A transport-level failure must surface as 502 with an XML body. That can only be proven by making upstream
# fail, so it belongs to the mocked suite rather than to curl against a live v4.
Add-Result SKIP 'upstream/transport failure -> HTTP 502 with an XML body' 'covered by the shipped suite' 'not provable from curl without breaking upstream' 'run pytest -m "not live" (guide step 13) - test_plugin_contract_compliance.py asserts it'

# --------------------------------------------------------------------- step 12 rate-limit pacing
$codes = @()
foreach ($i in 1..5) { $r = Invoke-CurlExe -Method GET -Url "$Base/api/$Key/languages.xml"; $codes += $r.Status }
if (@($codes | Where-Object { $_ -ne 200 }).Count -eq 0) { Add-Result PASS 'five rapid requests all answer 200 (no burst failure)' '5x HTTP 200' ($codes -join ' ') }
else { Add-Result FAIL 'five rapid requests all answer 200 (no burst failure)' '5x HTTP 200' ($codes -join ' ') 'languages.xml is TTL-cached after the first call; a non-200 here means upstream is rejecting us or the cache is not engaged' }

if ($logFile) {
    # Match STATUS shapes, not the bare digits '429'. A plain search matched the client port in
    # `127.0.0.1:44298 - "GET ... 404"` and reported a rate-limit problem that did not exist (measured).
    # These patterns mirror what v4client.py actually writes: httpx logs '"HTTP/1.1 429 Too Many Requests"' and
    # the client logs 'v4 GET /updates -> 429; backing off ...'.
    $hits = @(Select-String -LiteralPath $logFile -Pattern 'HTTP/1\.\d 429|-> 429(;| )|429 Too Many Requests')
    if ($hits.Count -eq 0) { Add-Result PASS 'no upstream 429 responses in the server log for this run' 'no "HTTP/1.1 429" or "-> 429; backing off" lines' "0 such lines in $logFile" }
    else { Add-Result WARN 'no upstream 429 responses in the server log for this run' 'no "HTTP/1.1 429" or "-> 429; backing off" lines' ("{0} line(s) in {1}" -f $hits.Count, $logFile) 'min_request_interval and retry/backoff are load-bearing: raise MIN_REQUEST_INTERVAL or lower your fan-out' }
} else {
    Add-Result SKIP 'no upstream 429 responses in the server log for this run' 'log file readable' 'no confirmed log (canary not found)' 'pass -LogPath C:\path\mptvseries_api.log'
}

# --------------------------------------------------------------------- step 13 optional: the shipped suite
# The source zip carries the full mocked suite (no key, no network). It is the only cheap way to see whether
# the package you are testing agrees with what curl just observed over the live surface.
$suite = Invoke-SuiteCheck   # $null unless -RunPytest was passed
if ($suite) {
    if ($suite.Ok) { Add-Result PASS 'shipped test suite agrees with what curl just saw' 'exit 0, all tests pass' $suite.Summary }
    # PowerShell escapes with a backtick, not a backslash: `\"` inside a double-quoted string is a parse error
    # (measured). A single-quoted literal can carry the inner double quotes untouched.
    else { Add-Result FAIL 'shipped test suite agrees with what curl just saw' 'exit 0, all tests pass' $suite.Summary 'which package are you testing? run: python -c "import mptvseries_api as t; print(t.__file__, t.__version__)"' }
} else {
    Add-Result SKIP 'shipped test suite agrees with what curl just saw' 'run with -RunPytest' 'not requested, or pytest not installed' 'guide step 13: pytest -q (mocked upstream, no key, no network)'
}

# ===================================================================== report
$counts = @{}
foreach ($s in @('PASS', 'FAIL', 'WARN', 'SKIP')) { $counts[$s] = @($results | Where-Object { $_.Status -eq $s }).Count }
$total = $results.Count
$statusText = 'ALL GREEN'
if ($counts['FAIL'] -gt 0) { $statusText = ("{0} FAILURE(S)" -f $counts['FAIL']) }
if (-not $Report) { $Report = Join-Path $Work ('curl-test-report-{0}.md' -f (Get-Date).ToString('yyyyMMdd-HHmmss')) }

$lines = New-Object System.Collections.Generic.List[string]
$lines.Add('# mptvseries_api curl test report (Windows)')
$lines.Add('')
$lines.Add('- generated: ' + (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'))
$lines.Add("- target: ``$Base`` (apikey segment used in URLs: ``$Key``)")
$lines.Add("- build reported by /healthz: ``$actualVersion``  (expected ``$Version``)")
$lines.Add("- fixtures: series ``$Series``, alt language ``$AltLanguage``, search ``$SearchTerm``")
$lines.Add('- PowerShell: ' + $PSVersionTable.PSVersion.ToString() + ' | curl.exe: ' + ((& $curlExe --version | Select-Object -First 1)))
$lines.Add("- work dir: ``$Work`` (every downloaded body and zip is still there for inspection)")
$lines.Add("- server log inspected: ``$(if ($logFile) { $logFile } else { 'NOT FOUND - log-based checks were skipped' })``")
$lines.Add('')
$lines.Add(("## Result: {0} - {1} checks ({2} pass, {3} fail, {4} warn, {5} skip)" -f $statusText, $total, $counts['PASS'], $counts['FAIL'], $counts['WARN'], $counts['SKIP']))
$lines.Add('')

$notPass = @($results | Where-Object { $_.Status -ne 'PASS' })
if ($notPass.Count -gt 0) {
    $lines.Add('## Failures and warnings (fix these first)')
    $lines.Add('')
    $lines.Add('```')
    foreach ($n in $notPass) {
        $lines.Add(("[{0}] {1} - {2}" -f $n.Id, $n.Status, $n.Name))
        $lines.Add('    expected: ' + $n.Expected)
        $lines.Add('    actual:   ' + $n.Actual)
        if ($n.Hint) { $lines.Add('    hint:     ' + $n.Hint) }
        if ($n.Note) { $lines.Add('    note:     ' + $n.Note) }
    }
    $lines.Add('```')
    $lines.Add('')
}

$lines.Add('## Every check')
$lines.Add('')
$lines.Add('| id | result | check | expected | measured |')
$lines.Add('|---|---|---|---|---|')
# A cell may contain '|' (e.g. the check named "...carries XML|Banners|Zip"), which would split a markdown row.
# Escaped here and only here, so the console keeps the readable form.
function Convert-Cell { param([string]$s) if ($null -eq $s) { return '' }; $s.Replace('|', '\|') }
foreach ($x in $results) { $lines.Add(("| {0} | {1} | {2} | {3} | {4} |" -f $x.Id, $x.Status, (Convert-Cell $x.Name), (Convert-Cell $x.Expected), (Convert-Cell $x.Actual))) }
$lines.Add('')
$lines.Add('## Reading this report')
$lines.Add('')
$lines.Add('- Counts are NODE counts from a real XML parser, not `findstr`/`grep -c` line counts. The proxy emits')
$lines.Add('  one-line XML, so a line count answers 1 for a full document and 1 for an empty one; that is the bug')
$lines.Add('  in CURL_TESTING.md''s own assertions. Node counts tell those apart.')
$lines.Add('- HTTP here is always `curl.exe`, never Invoke-WebRequest/Invoke-RestMethod, and redirects are not')
$lines.Add('  followed: a 3xx on /banners/ is itself the defect step 9 hunts for.')
$lines.Add("- Exit code 2 means nothing was checked (no curl.exe, server unreachable), not 'clean' - same convention")
$lines.Add('  as the repo''s own tools.')
$lines.Add('- A WARN is not a defect but is worth reading: expired-looking credentials, an http:// mirrorpath, extra')
$lines.Add('  zip entries, and empty update windows all land here.')
$lines.Add("- To report a failure upstream: paste the check id, the URL from 'check', the saved body under ``$Work``,")
$lines.Add("  and the last lines of ``$(if ($logFile) { $logFile } else { 'the server log' })``.")

Set-Content -LiteralPath $Report -Value $lines -Encoding UTF8

if ($notPass.Count -gt 0) { Write-Host ''; foreach ($n in $notPass) { Write-Host ("[{0}] {1} - {2}" -f $n.Id, $n.Status, $n.Name) -ForegroundColor Red; Write-Host ("    expected: {0}" -f $n.Expected); Write-Host ("    actual:   {0}" -f $n.Actual); if ($n.Hint) { Write-Host ("    hint:     {0}" -f $n.Hint) } } }
Write-Host '----------------------------------------------------------------------'
Write-Host ("RESULT: {0} - {1} checks ({2} pass, {3} fail, {4} warn, {5} skip)" -f $statusText, $total, $counts['PASS'], $counts['FAIL'], $counts['WARN'], $counts['SKIP'])
Write-Host "report: $Report"
Write-Host "downloads kept in: $Work"

if ($counts['FAIL'] -gt 0) { exit 1 }
exit 0
