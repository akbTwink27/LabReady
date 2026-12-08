$ErrorActionPreference = 'Stop'
$runtime = Join-Path $PSScriptRoot 'runtime'
$models = Join-Path $PSScriptRoot 'models'
New-Item -ItemType Directory -Force -Path $runtime, $models | Out-Null

$server = Get-ChildItem $runtime -Recurse -Filter llama-server.exe | Select-Object -First 1
if (-not $server) {
    $releasesApi = 'https://api.github.com/repos/ggml-org/llama.cpp/releases'
    $release = Invoke-RestMethod "$releasesApi/latest"
    $pointer = $release.assets | Where-Object name -EQ 'nightly-tag.txt'
    if ($pointer) {
        $tagText = curl.exe --fail --silent --show-error --location --retry 3 $pointer.browser_download_url
        if ($LASTEXITCODE) { throw 'Could not download nightly-tag.txt.' }
        $tag = ([string]$tagText).Trim()
        if ($tag -notmatch '^b\d+$') { throw "Unexpected llama.cpp build tag: $tag" }
        $release = Invoke-RestMethod "$releasesApi/tags/$tag"
    }
    $build = $release.assets | Where-Object name -Match '^llama-.*-bin-win-cuda-12[.0-9]*-x64\.zip$' | Select-Object -First 1
    $dll = $release.assets | Where-Object name -Match '^cudart-llama-bin-win-cuda-12[.0-9]*-x64\.zip$' | Select-Object -First 1
    if (-not ($build -and $dll)) { throw 'Windows CUDA 12 assets missing from release.' }
    foreach ($asset in @($dll, $build)) {
        $zip = Join-Path $runtime $asset.name
        curl.exe -fL --retry 3 -o $zip $asset.browser_download_url
        if ($LASTEXITCODE) { throw "Download failed: $($asset.name)" }
        Expand-Archive -LiteralPath $zip -DestinationPath $runtime -Force
    }
    $server = Get-ChildItem $runtime -Recurse -Filter llama-server.exe | Select-Object -First 1
    if (-not $server) { throw 'llama-server.exe missing from archive.' }
}

$model = Join-Path $models 'm-prometheus-7b-q4_k_m.gguf'
if (-not (Test-Path -LiteralPath $model)) {
    $url = 'https://huggingface.co/divish/M-Prometheus-7B-Q4_K_M-GGUF/resolve/main/m-prometheus-7b-q4_k_m.gguf'
    curl.exe -fL --retry 3 -C - -o "$model.part" $url
    if ($LASTEXITCODE) { throw 'Model download incomplete.' }
    Move-Item -LiteralPath "$model.part" -Destination $model
}
$env:PATH = "$runtime;$env:PATH"
& $server.FullName -m $model -ngl all -c 32768 -np 1 --host 127.0.0.1 --port 8083
exit $LASTEXITCODE
