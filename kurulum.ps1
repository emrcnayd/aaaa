# ============================================================
#  E-Tebligat Takip - Otomatik Kurulum (PowerShell)
#  Python 3.12 indirir, sanal ortam kurar, uygulamayi baslatir
# ============================================================
$ErrorActionPreference = "Stop"

# --- 1) Python 3.12 varsa kullan, yoksa indir ve sessiz kur ---
$py312 = $null
foreach ($a in @("3.12","3.12-32","3.12t")) {
    try { & py -$a -c "import sys" 2>$null; if ($LASTEXITCODE -eq 0) { $py312 = $a; break } } catch {}
}
if (-not $py312) {
    # Microsoft Store/nuget paketleri yerine python.org yükleyicisini dene
    $url = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
    $tmp = "$env:TEMP\python-3.12.8-amd64.exe"
    Write-Host "Python 3.12 bulunamadi, indiriliyor..." -ForegroundColor Yellow
    Invoke-WebRequest -Uri $url -OutFile $tmp
    Start-Process $tmp -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1" -Wait
    $py312 = "3.12"
}
Write-Host "Python surumu: $(py -$py312 -V)" -ForegroundColor Green

# --- 2) Sanal ortam (proje klasorunde calisir) ---
Set-Location $PSScriptRoot
if (-not (Test-Path ".\venv312")) {
    py -$py312 -m venv venv312
}
& .\venv312\Scripts\Activate.ps1

# --- 3) Bagimliliklar ---
python -m pip install --upgrade pip
pip install streamlit requests pillow ddddocr onnxruntime numpy
if ($LASTEXITCODE -ne 0) {
    Write-Host "ddddocr/onnxruntime kurulamadi -> yedek motorla devam ediliyor." -ForegroundColor Yellow
    pip install pytesseract
}

# --- 4) OCR testi + hata gunlugu açık sekilde baslat ---
python -c "import captcha_ocr as c; print('OCR motoru mevcut:', c.mevcut_mu()); [print(' -', h) for h in c.son_hatalar()]"
$env:GIB_CAPTCHA_DEBUG = "1"
streamlit run app.py
