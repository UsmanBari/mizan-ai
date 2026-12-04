# Deployment Guide — Mizan AI

**Architecture**:
- **Backend**: FastAPI + pre-baked `store.pkl` (9 PSX FY2026 filings + 5,211 chunks/vectors + 108 verified facts, `MIZAN_USE_RERANKER=false`) on **Hugging Face Spaces** (`usmanbari2005/mizan-ai`, Docker Space, free CPU, port `7860`).
- **Frontend**: Next.js 15 App Router on **Vercel** (`NEXT_PUBLIC_API_URL` pointing to the HF Space).
- **CI/CD**: `.github/workflows/ci.yml` runs `pytest` + `npm run build` on every push/PR, and uploads `hf_space/` to `usmanbari2005/mizan-ai` on every push to `main` via `HF_TOKEN`. Vercel auto-deploys from GitHub.
- **Observability & Fallback**: Optional **Langfuse** free cloud tracing + automatic **Groq** fallback when Gemini fails after retries (`GROQ_API_KEY`).

---

## 1. Langfuse (Free Cloud Observability)

1. Go to [https://cloud.langfuse.com](https://cloud.langfuse.com) and sign in (GitHub or Google).
2. Click **Create Organization** → enter `mizan-ai` → **Create**.
3. Click **New Project** → name it `mizan-ai` → **Create**.
4. In the left sidebar, click **Settings** → **API Keys** → **Create new API keys**.
5. Copy all three values shown in the modal:
   - `LANGFUSE_SECRET_KEY` (`sk-lf-...`)
   - `LANGFUSE_PUBLIC_KEY` (`pk-lf-...`)
   - `LANGFUSE_HOST` (`https://cloud.langfuse.com` or `https://us.cloud.langfuse.com` / `https://eu.cloud.langfuse.com` matching the dashboard region shown)

*If Langfuse keys are omitted, tracing stays off cleanly with zero impact on requests.*

---

## 2. Hugging Face Spaces (Backend, Port 7860)

### 2A. Create an Access Token & Space on Hugging Face
1. Log in to [https://huggingface.co](https://huggingface.co) as `usmanbari2005`.
2. Go to **Profile (top right)** → **Access Tokens** → **+ Create new token**.
   - Select **Write** (or Fine-grained with **"Write access to contents/settings of your Spaces"**).
   - Name it `github-actions-mizan` → **Create token** → copy `hf_...`.
3. Click **+ New Space** (or visit [https://huggingface.co/new-space](https://huggingface.co/new-space)):
   - **Owner**: `usmanbari2005`
   - **Space name**: `mizan-ai`
   - **License**: `mit`
   - **Select the Space SDK**: **Docker** → choose **Blank** template.
   - **Space hardware**: **CPU basic · 2 vCPU · 16 GB · FREE**.
   - **Visibility**: **Public**.
   - Click **Create Space**.

### 2B. Add Space Secrets & Variables
Inside your Space (`https://huggingface.co/spaces/usmanbari2005/mizan-ai`):
1. Click the **Settings** tab (top right of the Space).
2. Scroll to **Variables and secrets**:
   - Click **New secret** → Name: `MIZAN_LLM_API_KEY` → Value: your Gemini API key → **Save**.
   - Click **New secret** → Name: `GROQ_API_KEY` → Value: your Groq API key (`gsk_...`, enables automatic retry fallback if Gemini fails) → **Save**.
   - Click **New secret** → Name: `LANGFUSE_SECRET_KEY` → Value: `sk-lf-...` → **Save**.
   - Click **New secret** → Name: `LANGFUSE_PUBLIC_KEY` → Value: `pk-lf-...` → **Save**.
   - Click **New variable** → Name: `LANGFUSE_HOST` → Value: `https://cloud.langfuse.com` (or `https://us.cloud.langfuse.com`) → **Save**.
   - *(Optional)* Click **New variable** → Name: `MIZAN_LLM_MODEL` → Value: `gemini-3.5-flash-lite` → **Save**.

### 2C. Add `HF_TOKEN` Secret to GitHub Actions
1. Open your GitHub repo (`https://github.com/UsmanBari/mizan-ai`).
2. Go to **Settings** → **Secrets and variables** → **Actions**.
3. Click **New repository secret**:
   - **Name**: `HF_TOKEN`
   - **Secret**: paste your `hf_...` token from step 2A.
   - Click **Add secret**.
4. Once PRs are merged to `main`, `.github/workflows/ci.yml` automatically uploads the backend + baked `/data/store.pkl` to `usmanbari2005/mizan-ai` and triggers the Docker build.
5. Verify the backend URL is live by opening:
   `https://usmanbari2005-mizan-ai.hf.space/health`
   Expect `{"status":"ok","store":"memory","llm":"gemini-3.5-flash-lite","documents":9}`.

---

## 3. Vercel (Frontend)

1. Go to [https://vercel.com](https://vercel.com) and sign in with GitHub.
2. Click **Add New…** → **Project**.
3. Select **Import** next to `UsmanBari/mizan-ai`.
4. Under **Configure Project**:
   - **Framework Preset**: Next.js (auto-detected).
   - **Root Directory**: click **Edit** → choose `frontend` → **Continue**.
5. Expand **Environment Variables**:
   - **Key**: `NEXT_PUBLIC_API_URL`
   - **Value**: `https://usmanbari2005-mizan-ai.hf.space` *(no trailing slash)*
   - Click **Add**.
6. Click **Deploy**.
7. Once deployed (e.g. `https://mizan-ai.vercel.app`), optionally lock down CORS in HF Space **Settings** → **New variable** `MIZAN_CORS_ORIGINS` = `https://mizan-ai.vercel.app,http://localhost:3000` (all `*.vercel.app` origins are also matched by `cors_origin_regex` by default).
