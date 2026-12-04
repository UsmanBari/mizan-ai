FROM python:3.12-slim
WORKDIR /app/backend
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# headless Chromium for PSX market data (mizan/market.py)
RUN python -m playwright install --with-deps chromium
COPY backend/ /app/backend/
COPY eval/results/ /app/eval/results/
COPY eval/data/psx_labels.csv eval/data/psx_reports.csv /app/eval/data/
ENV MIZAN_DATA_DIR=/data \
    MIZAN_USE_RERANKER=false
RUN mkdir -p /data/uploads \
 && python -c "import gzip, pickle, numpy as np; s=pickle.load(gzip.open('/app/backend/demo_store.pkl.gz','rb')); s._vecs={k:np.asarray(v,dtype=np.float32) for k,v in s._vecs.items()}; pickle.dump(s, open('/data/store.pkl','wb'))" \
 && rm -f /app/backend/demo_store.pkl.gz \
 && chmod -R 777 /data
EXPOSE 7860
CMD ["sh", "-c", "uvicorn mizan.api.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
