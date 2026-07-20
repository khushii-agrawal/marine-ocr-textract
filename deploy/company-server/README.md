# Company local server deployment

Marine OCR can run on a company-owned Linux or Windows server without Docker.
The server only needs Python, internet access to AWS Textract/S3 and Gemini, and
enough disk for SQLite/runtime files.

## Recommended shape

- App runs as an internal service.
- Streamlit listens on `127.0.0.1:8501`.
- Nginx/IIS/reverse proxy exposes the app on the company network.
- Original PDFs, processed files, and Textract cache go to S3.
- SQLite/local runtime files stay in `storage/` and must be backed up.

## Production `.env`

Create `.env` in the project root.

```env
APP_STORAGE_BACKEND=s3
OCR_CACHE_BACKEND=s3
S3_BUCKET=your-private-bucket-name
S3_PREFIX=marine-ocr
AWS_REGION=ap-south-1
GEMINI_API_KEY=your-gemini-key
```

If this is not an AWS machine, the server still needs AWS credentials. Use one
of these:

- company-approved AWS SSO/profile available to the service user
- environment-provided AWS keys from a secure server secret store
- an on-prem AWS IAM Roles Anywhere setup, if your company uses it

Do not hard-code AWS secrets in source code.

## Linux server

Install packages:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx git
```

Install app:

```bash
cd /opt
sudo git clone <your-repo-url> MarineOCR
sudo chown -R $USER:$USER /opt/MarineOCR
cd /opt/MarineOCR
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m unittest discover -s tests
```

Run manually once:

```bash
source .venv/bin/activate
streamlit run app.py --server.address=127.0.0.1 --server.port=8501 --server.headless=true
```

Then install a service using `marine-ocr-linux.service` from this folder.
Edit `User`, `Group`, and `WorkingDirectory` before copying it.

```bash
sudo cp deploy/company-server/marine-ocr-linux.service /etc/systemd/system/marine-ocr.service
sudo systemctl daemon-reload
sudo systemctl enable marine-ocr
sudo systemctl start marine-ocr
sudo systemctl status marine-ocr
```

Logs:

```bash
journalctl -u marine-ocr -f
```

## Windows server

Install:

- Python 3.11 or 3.12
- Git
- Optional: IIS with reverse proxy, or Nginx for Windows

Install app in PowerShell:

```powershell
cd C:\
git clone <your-repo-url> MarineOCR
cd C:\MarineOCR
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Run manually once:

```powershell
.\.venv\Scripts\streamlit.exe run app.py --server.address=127.0.0.1 --server.port=8501 --server.headless=true
```

For always-on service, use one company-approved method:

- Windows Task Scheduler at startup
- NSSM wrapping `streamlit.exe`
- Windows service manager used by your IT team

For Task Scheduler, use `windows-task-scheduler.md` and
`run-marine-ocr.ps1` from this folder.

Command to run:

```text
C:\MarineOCR\.venv\Scripts\streamlit.exe run C:\MarineOCR\app.py --server.address=127.0.0.1 --server.port=8501 --server.headless=true
```

Working directory:

```text
C:\MarineOCR
```

## Access control

Do not expose raw port `8501` to everyone.

Use one of:

- company VPN/internal network only
- Nginx/IIS basic authentication
- Microsoft/Google SSO in front of the app
- firewall allow-list for office IPs

## Backup

Back up these local paths:

```text
storage/*.sqlite3*
storage/feedback/*
storage/header_overrides.json
```

S3 already holds uploaded PDFs, processed outputs, and Textract cache when S3
storage is enabled.
