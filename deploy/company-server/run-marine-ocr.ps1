$ErrorActionPreference = "Stop"

$AppDir = "C:\MarineOCR"
$Python = Join-Path $AppDir ".venv\Scripts\python.exe"
$Streamlit = Join-Path $AppDir ".venv\Scripts\streamlit.exe"

Set-Location $AppDir

if (-not (Test-Path $Python)) {
    py -3 -m venv .venv
}

& $Python -m pip install --upgrade pip
& $Python -m pip install -r requirements.txt

& $Streamlit run app.py `
    --server.address=127.0.0.1 `
    --server.port=8501 `
    --server.headless=true
