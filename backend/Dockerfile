FROM python:3.12-slim
WORKDIR /app/backend
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# headless Chromium for PSX market data (mizan/market.py)
RUN python -m playwright install --with-deps chromium
COPY backend/ /app/backend/
COPY eval/results/ /app/eval/results/
ENV MIZAN_DATA_DIR=/data
EXPOSE 8000
CMD ["uvicorn", "mizan.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
