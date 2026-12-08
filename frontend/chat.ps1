param(
    [Parameter(Mandatory)]
    [ValidateSet('setup', 'dev', 'check', 'build')]
    [string]$Action
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$upstream = Join-Path $PSScriptRoot '.upstream'
$chat = Join-Path $upstream 'ui/apps/chat'
$tag = 'b13077'
$archiveHash = '13F13DB5B118A6C82D5E5106F5C44FDAA870322802A0FADA96F02A9A8DA2B366'
$sourceMarker = Join-Path $upstream $tag

Push-Location $root
try {
    if ($Action -eq 'setup' -and -not (Test-Path -LiteralPath $sourceMarker)) {
        New-Item -ItemType Directory -Force -Path $upstream | Out-Null
        $archive = Join-Path $upstream "llama.cpp-$tag.zip"
        try {
            curl.exe --fail --silent --show-error --location --retry 3 -o $archive "https://codeload.github.com/ggml-org/llama.cpp/zip/refs/tags/$tag"
            if ($LASTEXITCODE) { throw "Could not download llama.cpp $tag." }
            if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $archiveHash) {
                throw "Unexpected checksum for llama.cpp $tag."
            }
            tar.exe -xf $archive -C $upstream --strip-components 1 "llama.cpp-$tag/ui" "llama.cpp-$tag/LICENSE"
            if ($LASTEXITCODE) { throw "Could not extract the Llama Chat sources." }
            New-Item -ItemType File -Path $sourceMarker | Out-Null
        }
        finally {
            if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive }
        }
    }

    if (-not (Test-Path -LiteralPath $sourceMarker)) {
        throw 'Run .\frontend\chat.ps1 setup first.'
    }

    foreach ($patchName in @('labready.patch', 'labs-drop.patch')) {
        $patch = Join-Path $PSScriptRoot $patchName
        git -c core.autocrlf=false apply --reverse --check --directory=frontend/.upstream $patch 2>$null
        if ($LASTEXITCODE) {
            git -c core.autocrlf=false apply --directory=frontend/.upstream $patch
            if ($LASTEXITCODE) { throw "Could not apply $patchName." }
        }
    }

    $labsRoute = Join-Path $chat 'src/routes/labs'
    New-Item -ItemType Directory -Force -Path $labsRoute | Out-Null
    Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'labs') -File | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $labsRoute -Force
    }

    Set-Location -LiteralPath $chat
    $env:LLAMA_BUILD_NUMBER = $tag
    $env:VITE_PUBLIC_AGENTIC = 'false'
    $env:VITE_PUBLIC_HUGGING_FACE = 'false'

    switch ($Action) {
        'setup' {
            npm.cmd ci --legacy-peer-deps --no-audit --no-fund
            if ($LASTEXITCODE) { throw "Llama Chat dependency installation failed." }
            Set-Location -LiteralPath (Join-Path $upstream 'ui/lib/demo')
            npm.cmd ci --no-audit --no-fund
        }
        'dev' { npm.cmd exec -- vite dev --host 127.0.0.1 --port 5173 --strictPort }
        'check' { npm.cmd run check }
        'build' { npm.cmd run build }
    }
    if ($LASTEXITCODE) { throw "Llama Chat $Action failed with exit code $LASTEXITCODE." }
}
finally {
    Pop-Location
}
