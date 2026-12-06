# Canopy server (FastAPI). Built by deploy/setup_server.sh and deploy/update.sh.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY tools ./tools
RUN useradd --system --uid 10001 --home /app canopy && install -d -o canopy -m 700 /data /logins
USER canopy
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
