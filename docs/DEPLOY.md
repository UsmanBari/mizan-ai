# Deployment Guide — Mizan AI

**Architecture (100% Free, Zero Credit Card Required)**:
- **Backend**: FastAPI + pre-baked `store.pkl` (9 PSX FY2026 filings + 5,211 chunks + 108 verified facts) on **Render** Free Web Service (`backend/Dockerfile.render`, `512 MB` RAM, `MIZAN_RETRIEVER_KIND=bm25x`, `MIZAN_USE_RERANKER=false`). Our PSX v2 ablation shows `agent | bm25` (`0.885`) matches `agent | hybridx` (`0.881`, McNemar `p = 1.0000`) while staying well below Render's 512 MB RAM ceiling.
- **Frontend**: Next.js 15 App Router on **Netlify** (or Vercel) (`NEXT_PUBLIC_API_URL` pointing to Render URL).
- **CI/CD**: `.github/workflows/ci.yml` runs `pytest` + `npm run build` on every push/PR, and both Render and Vercel auto-deploy on push to `main`.
- **Observability & Fallback**: **Langfuse Cloud v4** (`/api/public/otel/v1/traces`) + automatic **Groq** retry fallback when Gemini fails (`GROQ_API_KEY`).

---

## 1. Langfuse (Free Cloud Observability)

1. Go to [https://cloud.langfuse.com](https://cloud.langfuse.com) and sign in.
2. Create organization `mizan-ai` and project `mizan-ai`.
3. In **Settings → API Keys → Create new API keys**, copy:
   - `LANGFUSE_SECRET_KEY` (`sk-lf-...`)
   - `LANGFUSE_PUBLIC_KEY` (`pk-lf-...`)
   - `LANGFUSE_HOST` (`https://cloud.langfuse.com`)

---

## 2. Render.com (Free Backend Web Service — No Credit Card)

1. Go to **[https://dashboard.render.com](https://dashboard.render.com)** and sign in with **GitHub**.
2. Click **New +** → **Web Service** (or **New +** → **Blueprint** if importing `render.yaml`).
3. Select **Build and deploy from a Git repository** → connect **`UsmanBari/mizan-ai`** (`main` branch).
4. Configure these exact settings:
   - **Name**: `mizan-ai-api`
   - **Language / Runtime**: **Docker**
   - **Dockerfile Path**: `./backend/Dockerfile.render`
   - **Docker Build Context Directory**: `.` *(important: repo root, a single dot)*
   - **Instance Type**: **Free** (`$0 / month`, 512 MB RAM)
5. Under **Environment Variables** (click **Add Environment Variable**):
   - `MIZAN_LLM_API_KEY` = your Gemini API key
   - `GROQ_API_KEY` = your Groq API key (`gsk_...`, optional automatic fallback)
   - `LANGFUSE_PUBLIC_KEY` = `pk-lf-...`
   - `LANGFUSE_SECRET_KEY` = `sk-lf-...`
   - `LANGFUSE_HOST` = `https://cloud.langfuse.com`
6. Click **Create Web Service**. Render builds in ~1 minute and gives you a URL like:
   `https://mizan-ai-api.onrender.com`
7. Open `https://<your-render-service>.onrender.com/health` — expect:
   `{"status":"ok","store":"memory","llm":"gemini-3.5-flash-lite","documents":9}`

*(Note: Free Render services sleep after 15 min idle and take ~30–50s to wake on the first request.)*

---

## 3. Netlify (Free Frontend)

The root [`netlify.toml`](../netlify.toml) pre-configures `base = "frontend"`, `command = "npm run build"`, `publish = "out"`, and `NETLIFY_NEXT_PLUGIN_SKIP = "true"`, and [`frontend/next.config.mjs`](../frontend/next.config.mjs) enables static HTML export (`output: "export"`) whenever `NETLIFY` is set so every page is served directly without requiring Netlify's Next.js runtime plugin.

1. Go to **[https://app.netlify.com](https://app.netlify.com)** and sign in with **GitHub**.
2. Click **Add new site** → **Import an existing project** → choose **Deploy with GitHub** → select **`UsmanBari/mizan-ai`**.
3. Verify these build settings (under **Site configuration → Build & deploy → Continuous deployment → Build settings**):
   - **Branch to deploy**: `main`
   - **Base directory**: `frontend`
   - **Build command**: `npm run build`
   - **Publish directory**: `out` *(overridden automatically by `netlify.toml`, or set `out` in the UI too)*
4. Click **Add environment variables** → **New variable**:
   - **Key**: `NEXT_PUBLIC_API_URL`
   - **Value**: `https://mizan-ai-api-wap0.onrender.com` *(no trailing slash)*
5. Click **Deploy mizan-ai**. If an earlier deploy cached a stale build or showed `Page not found`, go to **Deploys → Trigger deploy → Clear cache and deploy site** and check the deploy log to confirm `frontend/out` was published.
6. *(Optional)* Copy your Netlify URL (e.g. `https://mizan-ai.netlify.app`) and add `MIZAN_CORS_ORIGINS` = `https://mizan-ai.netlify.app,http://localhost:3000` in Render Environment Variables (all `*.netlify.app` and `*.vercel.app` origins are also matched by `cors_origin_regex` by default).
