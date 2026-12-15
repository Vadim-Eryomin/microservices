FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py import_sqlite.py catalog.json ./
COPY api/ ./api/
COPY application/ ./application/
COPY cfp/ ./cfp/
COPY domain_schema/ ./domain_schema/
COPY delivery/ ./delivery/
COPY schemas/ ./schemas/
RUN useradd --create-home --uid 10001 app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health/ready')"
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000"]
