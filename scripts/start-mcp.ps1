$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Missing $python. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e '.[mcp]'"
}
& $python -m autodl_research_pilot.mcp_server
exit $LASTEXITCODE
