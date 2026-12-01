# Installs trio on native Windows (no WSL): the scripts in bin\ plus a .cmd launcher for each command.
#   git clone https://github.com/Kolltiech/trio ; cd trio ; .\install.ps1
#   irm https://raw.githubusercontent.com/Kolltiech/trio/main/install.ps1 | iex
# Piped, it clones (or updates) the repo under %LOCALAPPDATA%\trio\repo and installs from there. Safe to run again.
# Overrides: TRIO_BIN_DIR = where the scripts go (default %USERPROFILE%\.local\bin), TRIO_REPO_URL,
# TRIO_REPO_REF (pin a tag or commit). It changes nothing outside those folders: no registry, no PATH edit
# (it prints the one command that adds the folder to your PATH and leaves it to you).
# TRIO_LAUNCHERS=cmd forces .cmd launchers (less safe: see below). Normally real .exe launchers are written.
# TRIO_PYTHON = the Python the launchers run, instead of the automatic choice: a full path, or plain words such
# as `py -3.12` (letters, digits and . _ : - and spaces only).
# Needs Python 3.9 or newer (the `py` launcher or `python`) and git for the piped form.
# ASCII only on purpose: Windows PowerShell 5.1 reads a file without a byte-order mark as ANSI.

function Install-Trio {
    $ErrorActionPreference = 'Stop'
    $homeDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
    $bin = if ($env:TRIO_BIN_DIR) { $env:TRIO_BIN_DIR } else { Join-Path $homeDir '.local\bin' }
    $url = if ($env:TRIO_REPO_URL) { $env:TRIO_REPO_URL } else { 'https://github.com/Kolltiech/trio' }

    $here = $null
    if ($PSScriptRoot) { $here = $PSScriptRoot }
    if ($here -and (Test-Path -LiteralPath (Join-Path $here 'bin\trio_common.py'))) {
        $src = $here
    } else {
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'install: git is needed to fetch trio' }
        $local = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $homeDir 'AppData\Local' }
        $src = Join-Path $local 'trio\repo'
        if (Test-Path -LiteralPath (Join-Path $src '.git')) {
            Write-Host "updating $src"
            git -C $src fetch -q --tags origin
            if ($LASTEXITCODE -ne 0) { throw 'install: git fetch failed' }
            if (-not $env:TRIO_REPO_REF) {
                git -C $src pull --ff-only -q
                if ($LASTEXITCODE -ne 0) { throw 'install: git pull failed' }
            }
        } else {
            Write-Host "cloning $url into $src"
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $src) | Out-Null
            git clone -q $url $src
            if ($LASTEXITCODE -ne 0) { throw 'install: git clone failed' }
        }
        if ($env:TRIO_REPO_REF) {
            git -C $src checkout -q $env:TRIO_REPO_REF
            if ($LASTEXITCODE -ne 0) { throw 'install: git checkout failed' }
        }
    }

    # Which Python the launchers use, decided now (not at run time, where a failing script would run twice):
    # the `py -3` launcher if it works, else `python` if it really is Python 3.9+ (the Microsoft Store
    # placeholder named python.exe is not).
    $check = 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'
    $runner = $null
    $pyCmd = $null
    $pyArgs = @()
    if ($env:TRIO_PYTHON) {
        if (Test-Path -LiteralPath $env:TRIO_PYTHON -PathType Leaf) {
            $runner = '"' + $env:TRIO_PYTHON + '"'
            $pyCmd = $env:TRIO_PYTHON
        } elseif ($env:TRIO_PYTHON -match '^[A-Za-z0-9._: -]+$') {
            $runner = $env:TRIO_PYTHON
            $words = $env:TRIO_PYTHON -split ' +'
            $pyCmd = $words[0]
            $pyArgs = @($words | Select-Object -Skip 1)
        } else {
            throw 'install: TRIO_PYTHON must be the path of a program, or plain words such as: py -3.12'
        }
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & py -3 -c $check 2>$null
        $ok = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = $saved
        if ($ok) { $runner = 'py -3'; $pyCmd = 'py'; $pyArgs = @('-3') }
    }
    if (-not $runner -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & python -c $check 2>$null
        $ok = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = $saved
        if ($ok) { $runner = 'python'; $pyCmd = 'python' }
    }
    if (-not $runner) { throw 'install: Python 3.9 or newer is needed (install it from python.org or the Microsoft Store, then run this again)' }

    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    $n = 0
    foreach ($f in Get-ChildItem -LiteralPath (Join-Path $src 'bin') -File) {
        Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $bin $f.Name) -Force
        $n++
    }

    # command name -> script it runs. `trio` runs the `agents` script.
    $commands = [ordered]@{
        'trio' = 'agents'; 'agents' = 'agents'; 'team' = 'team'; 'gask' = 'gask'; 'xask' = 'xask'; 'cask' = 'cask'
        'lask' = 'lask'; 'trio-setup' = 'trio-setup'; 'trio-train' = 'trio-train'; 'trio-mcp' = 'trio-mcp'
        'trio-statusline' = 'trio-statusline'; 'trio-layout' = 'trio-layout'; 'trio-live' = 'trio-live'
    }

    # A real .exe launcher per command: cmd.exe never parses the arguments, so text with quotes and & in it cannot
    # run anything. Only if none can be made (or TRIO_LAUNCHERS=cmd) the .cmd launchers are written, with a warning.
    $kind = 'cmd'
    if ($env:TRIO_LAUNCHERS -ne 'cmd') {
        $mk = Join-Path $bin 'trio_mkexe.py'
        # Windows PowerShell 5.1 turns a native command's stderr line into a terminating error while
        # ErrorActionPreference is Stop: switch it off for this one call and look at the exit code instead.
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $why = (& $pyCmd @pyArgs $mk $bin 2>&1 | ForEach-Object { "$_" } | Out-String).Trim()
            $code = $LASTEXITCODE
        } catch {
            $why = "$_"
            $code = 1
        } finally {
            $ErrorActionPreference = $saved
        }
        if ($code -eq 0) { $kind = 'exe' }
    } else {
        $why = 'TRIO_LAUNCHERS=cmd'
    }
    # one kind of launcher per command: the other kind's file would win (or lose) by PATHEXT order, so it goes
    $other = if ($kind -eq 'exe') { '.cmd' } else { '.exe' }
    foreach ($name in $commands.Keys) {
        $old = Join-Path $bin "$name$other"
        if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force }
    }
    if ($kind -ne 'exe') {
        $ascii = New-Object System.Text.ASCIIEncoding
        foreach ($name in $commands.Keys) {
            $script = $commands[$name]
            # %* hands the arguments on, but cmd.exe has already parsed them (and runs & or | after a stray quote)
            $text = "@echo off`r`n$runner `"%~dp0$script`" %*`r`nexit /b %ERRORLEVEL%`r`n"
            [System.IO.File]::WriteAllText((Join-Path $bin "$name.cmd"), $text, $ascii)
        }
        Write-Host "WARNING: no .exe launchers could be made ($why)."
        Write-Host "WARNING: wrote .cmd launchers instead. cmd.exe parses the arguments of a .cmd file a second time, so text"
        Write-Host "WARNING: with quotes and & in it can run commands: do not give trio, team, gask, xask or cask text you do not control."
        Write-Host "WARNING: Run the scripts directly instead: $runner <folder>\team ..."
    }
    Write-Host "installed $n files and $($commands.Count) commands (launchers: .$kind, Python: $runner) -> $bin"

    $onPath = $false
    foreach ($p in ($env:PATH -split ';')) {
        if ($p -and ($p.TrimEnd('\') -ieq $bin.TrimEnd('\'))) { $onPath = $true }
    }
    if ($onPath) {
        Write-Host "$bin is on your PATH."
    } else {
        Write-Host "note: $bin is not on your PATH. To add it for your user, run:"
        $quoted = $bin.Replace("'", "''")
        Write-Host "  [Environment]::SetEnvironmentVariable('Path', '$quoted;' + [Environment]::GetEnvironmentVariable('Path', 'User'), 'User')"
        Write-Host "then open a new terminal."
    }
    foreach ($c in 'wt', 'claude', 'grok', 'gemini', 'codex') {
        if (-not (Get-Command $c -ErrorAction SilentlyContinue)) {
            Write-Host "note: '$c' is not installed (its pane/role is skipped until it is)"
        }
    }
    Write-Host 'next: run  trio setup'
}

Install-Trio
