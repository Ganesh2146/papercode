# PaperCode Full-Stack Clone — Deployment-Ready

Includes **4 switchable design systems** (ArXiv Print, CUDA Terminal, Tensor Pop, Linear Minimal), **static curated papers** (`data/papers/*.json`), **FastAPI + SQLite/PostgreSQL backend**, **real Python/NumPy/PyTorch unit tests**, **PDF.js resume parsing**, and **Puter.js live AI**.

---

## Option 1: 1-Click Full-Stack Deploy on Render (Free Tier)
1. Push this folder to a GitHub repository.
2. Go to [render.com](https://render.com) → **New +** → **Blueprint** → select your repo.
3. Render automatically reads `render.yaml`, installs dependencies, seeds the database on boot, and exposes your live URL with `/api/health` monitoring.
4. *(Optional)* Attach a free Neon/Supabase Postgres URL as `DATABASE_URL` in Render's Environment tab.

## Option 2: Zero-Backend Static Deploy on GitHub Pages (Instant & Free)
1. Push this folder to a GitHub repository (`main` branch).
2. In GitHub repo **Settings → Pages → Build and deployment**, set **Source** to **GitHub Actions**.
3. `.github/workflows/deploy-pages.yml` automatically publishes `frontend/index.html` with Pyodide in-browser Python execution, PDF.js parsing, and Puter.js live AI.

## Option 3: Railway or Vercel
- **Railway:** Connect repo → Railway auto-detects `railway.json` & `Procfile`.
- **Vercel:** Run `vercel --prod` (configured via `vercel.json` + `api/index.py`).

## Option 4: Docker (Self-Host / Fly.io / Cloud Run)
```bash
docker build -t papercode-clone .
docker run -p 8000:8000 -e PAPERCODE_JWT_SECRET=change-me papercode-clone
```

## Local Development & Verification
```bash
pip install -r requirements.txt
python tests/test_api.py
uvicorn backend.main:app --reload --port 8000
```
Open `http://localhost:8000` (API Swagger docs at `http://localhost:8000/docs`).
