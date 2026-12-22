FROM python:3.12-slim-bookworm
WORKDIR /service
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY store.py app.py metadata.py worker.py rules.json startpage.py events.py ./
COPY --chown=10001:10001 start ./start
COPY --chown=10001:10001 install ./install
ENV GUNICORN_CMD_ARGS="--no-control-socket"
USER 10001:10001
HEALTHCHECK --interval=10s --timeout=4s --start-period=10s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health',timeout=2)"
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "30", "app:app"]
