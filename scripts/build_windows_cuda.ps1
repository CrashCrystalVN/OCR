# Build on a CUDA laptop. Existing dist and shortcuts are left intact.
[CmdletBinding()]
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$bundle = Join-Path $root ('build\cuda_' + (Get-Date -Format 'yyyyMMdd_HHmmss'))
$envDir = Join-Path $root '.venv-booksort-cu121'
$python = Join-Path $envDir 'Scripts\python.exe'
function Invoke-BookSortPython {
    & $python @args
    if ($LASTEXITCODE -ne 0) { throw "Python exit code $LASTEXITCODE" }
}
Push-Location -LiteralPath $root
try {
    foreach ($model in 'latin_g2_finetuned.pth','cover_mobilenetv3.pth') {
        if (-not (Test-Path -LiteralPath (Join-Path $root "training_easyocr\$model"))) { throw "Missing $model" }
    }
    if ($CheckOnly) {
        Write-Output "Preflight OK. Python 3.12 and a CUDA-capable NVIDIA driver required for full build."
        return
    }
    if (-not (Test-Path -LiteralPath $python)) {
        & py -3.12 -m venv $envDir
        if ($LASTEXITCODE -ne 0) { throw 'Could not create Python 3.12 venv' }
    }
    Invoke-BookSortPython -m pip install --upgrade pip
    Invoke-BookSortPython -m pip install 'torch==2.5.1+cu121' 'torchvision==0.20.1+cu121' --index-url https://download.pytorch.org/whl/cu121
    Invoke-BookSortPython -m pip install -r requirements.txt 'pyinstaller>=6.10,<7'
    Invoke-BookSortPython -m pip check
    Invoke-BookSortPython -c "import torch, torchvision; assert torch.cuda.is_available(), 'CUDA unavailable'; print(torch.cuda.get_device_name(0),torch.version.cuda,torch.cuda.get_device_capability(0)); assert 'sm_75' in torch.cuda.get_arch_list(); print(torch.ones(1,device='cuda').item())"
    # Stage stock weights once on the build host so a new installation works offline.
    Invoke-BookSortPython -c "from booksort.vision.local_models import easyocr_dir, load_reader; load_reader('.', False, print); assert easyocr_dir('.'), 'Missing EasyOCR base weights'"
    Invoke-BookSortPython -c 'import build_app, sys; build_app.build_exe(output_root=sys.argv[1])' $bundle
    $exe = Join-Path $bundle 'dist\BookSortAI\BookSortAI.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'Missing executable' }
    $probe = New-Item -ItemType Directory -Path (Join-Path $bundle 'verify')
    $oldData = $env:BOOKSORT_DATA_DIR
    $oldOCR = $env:EASYOCR_MODULE_PATH
    try {
        $env:BOOKSORT_DATA_DIR = $probe.FullName
        $env:EASYOCR_MODULE_PATH = $probe.FullName
        $run = Start-Process -FilePath $exe -ArgumentList '--check-ocr check.json' -WorkingDirectory $probe.FullName -PassThru -WindowStyle Hidden
        if (-not $run.WaitForExit(120000)) { throw 'Timed out waiting for packaged OCR' }
        $report = Get-Content -LiteralPath (Join-Path $probe.FullName 'check.json') -Encoding UTF8 -Raw | ConvertFrom-Json
        if ($run.ExitCode -ne 0 -or -not $report.ok -or -not $report.cuda) {
            throw "Packaged CUDA verification failed. See $($probe.FullName)\check.json"
        }
        Write-Output $report
    } finally {
        $env:BOOKSORT_DATA_DIR = $oldData
        $env:EASYOCR_MODULE_PATH = $oldOCR
    }
    Write-Output $exe
} finally {
    Pop-Location
}
