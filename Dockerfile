FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system langbrain \
    && useradd --system --gid langbrain --home-dir /app langbrain \
    && chown -R langbrain:langbrain /app

# Versioni esatte di tutte le dipendenze (requirements.lock): la build è riproducibile.
COPY requirements.txt requirements.lock ./
RUN python -m pip install --upgrade pip \
    && python -m pip install --no-deps -r requirements.lock \
    && python -m pip check

COPY --chown=langbrain:langbrain . .

USER langbrain

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=3).read()" || exit 1

# Più processi (LANGBRAIN_WORKERS, predefinito auto): lo stato condiviso, i compiti in background e i blocchi sono in app/core/multiprocesso.py.
CMD ["python", "-m", "app.serve", "--host", "0.0.0.0", "--port", "8000"]
