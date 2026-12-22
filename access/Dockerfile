FROM python:3.12-slim-bookworm
WORKDIR /service
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir --only-binary=:all: Flask==3.1.3 gunicorn==27.0.1 argon2-cffi==25.1.0 PyYAML==6.0.3
COPY accounts.py app.py tools.json ./
COPY ui ./ui
ENV GUNICORN_CMD_ARGS="--no-control-socket"
USER 10002:10002
HEALTHCHECK --interval=8s --timeout=4s --start-period=8s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health',timeout=2)"
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "6", "--timeout", "30", "app:app"]
