# One image for the server and the folder agent (compose starts it with different commands).
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOARD_DB=/data/hoard.sqlite3

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hoard hoard
COPY agents agents
COPY modules modules

# The default user can be replaced in compose (user:) to match who may read the shares.
RUN useradd --system --uid 10001 --no-create-home hoard && mkdir /data && chown hoard /data
USER hoard
VOLUME /data

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/v1/info', timeout=4)"
CMD ["python", "-m", "uvicorn", "hoard.main:app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
