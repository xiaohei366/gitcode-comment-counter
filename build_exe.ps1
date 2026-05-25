$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ScriptDir
try {
    python -m PyInstaller `
        --onefile `
        --noconsole `
        --clean `
        --name gitcode-comment-counter `
        --distpath . `
        --workpath .\build `
        --specpath .\build `
        .\gitcode_comment_counter.py

    if (-not (Test-Path .\gitcode-comment-counter.exe)) {
        throw "PyInstaller completed but gitcode-comment-counter.exe was not created."
    }

    Write-Host "Created $ScriptDir\gitcode-comment-counter.exe"
}
finally {
    Pop-Location
}
