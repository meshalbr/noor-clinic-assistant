# Noor: AI receptionist for Saudi clinics. Build: docker build -t noor .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CLINIC_DB=/app/data/clinic.db CLINIC_LOG_DIR=/app/logs
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY assistant ./assistant
COPY config ./config
COPY web ./web
RUN useradd --create-home --uid 10001 noor && mkdir -p /app/data /app/logs && chown -R noor:noor /app
USER noor
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/api/health', timeout=4)"
CMD ["python", "-m", "uvicorn", "assistant.api.platform:app", "--host", "0.0.0.0", "--port", "8790"]
