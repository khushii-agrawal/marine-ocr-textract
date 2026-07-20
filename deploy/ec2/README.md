# EC2/VM deployment

This deploys Marine OCR without Docker on one Ubuntu EC2/VM.

## Assumptions

- Repo path on server: `/home/ubuntu/MarineOCR`
- Linux user: `ubuntu`
- App port: `127.0.0.1:8501`
- Public traffic goes through Nginx on port `80` or `443`
- AWS access uses the EC2 IAM role, not long-lived AWS keys

If your server path or user is different, edit `marine-ocr.service`.

## Install packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx git
```

## Install app

```bash
cd /home/ubuntu
git clone <your-repo-url> MarineOCR
cd MarineOCR
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m unittest discover -s tests
```

## Production environment

Create `/home/ubuntu/MarineOCR/.env`.

```env
APP_STORAGE_BACKEND=s3
OCR_CACHE_BACKEND=s3
S3_BUCKET=your-private-bucket-name
S3_PREFIX=marine-ocr
AWS_REGION=ap-south-1
GEMINI_API_KEY=your-gemini-key
```

Do not set `AWS_PROFILE` on EC2 when using an IAM role.
Do not put AWS access keys in `.env` if the instance role already has access.

## Install systemd service

```bash
sudo cp deploy/ec2/marine-ocr.service /etc/systemd/system/marine-ocr.service
sudo systemctl daemon-reload
sudo systemctl enable marine-ocr
sudo systemctl start marine-ocr
sudo systemctl status marine-ocr
```

Logs:

```bash
journalctl -u marine-ocr -f
```

## Install Nginx reverse proxy

```bash
sudo cp deploy/ec2/nginx-marine-ocr.conf /etc/nginx/sites-available/marine-ocr
sudo ln -s /etc/nginx/sites-available/marine-ocr /etc/nginx/sites-enabled/marine-ocr
sudo nginx -t
sudo systemctl reload nginx
```

Now open:

```text
http://<your-ec2-public-ip>
```

## Security checklist

- Keep S3 bucket private with Block Public Access enabled.
- EC2 security group should expose `80/443` to intended users only.
- Keep `8501` closed publicly; Streamlit listens on localhost only.
- Restrict `22` to your IP.
- Add HTTPS before production use.
- Add Nginx basic auth, VPN, or company SSO before letting employees use it.
- Back up `storage/*.sqlite3*` and `storage/feedback/*` if you keep SQLite/local feedback.
