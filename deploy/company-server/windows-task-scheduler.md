# Windows Task Scheduler setup

Use this when the company server is Windows and you want Marine OCR to start
automatically after reboot.

## App path

These commands assume:

```text
C:\MarineOCR
```

If your app is in a different folder, edit `run-marine-ocr.ps1`.

## One-time install

Open PowerShell as Administrator:

```powershell
cd C:\
git clone <your-repo-url> MarineOCR
cd C:\MarineOCR
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Create `C:\MarineOCR\.env` with production settings.

## Manual smoke test

```powershell
powershell.exe -ExecutionPolicy Bypass -File C:\MarineOCR\deploy\company-server\run-marine-ocr.ps1
```

Open this on the server:

```text
http://127.0.0.1:8501
```

Press `Ctrl+C` after confirming it starts.

## Create scheduled task

Open **Task Scheduler**.

Create Task:

- Name: `Marine OCR`
- Run whether user is logged on or not: enabled
- Run with highest privileges: enabled
- Trigger: At startup
- Action: Start a program

Program:

```text
powershell.exe
```

Arguments:

```text
-ExecutionPolicy Bypass -File C:\MarineOCR\deploy\company-server\run-marine-ocr.ps1
```

Start in:

```text
C:\MarineOCR
```

## Network access

The script binds Streamlit to localhost:

```text
127.0.0.1:8501
```

For company users, put IIS or Nginx for Windows in front of it and expose only
the proxy port such as `80` or `443`.

Do not open port `8501` directly to the whole network unless IT explicitly
accepts that risk.
