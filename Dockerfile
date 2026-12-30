# Moodison: one container, one SQLite file on a mounted volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MOODISON_DB=/data/moodison.db MOODISON_BRAIN=/app/examples/company_brain.md
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY moodison ./moodison
COPY examples ./examples
RUN pip install --no-cache-dir . && useradd -m moodison && mkdir -p /data && chown moodison /data
USER moodison
VOLUME /data
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health')" || exit 1
CMD ["moodison", "serve", "--host", "0.0.0.0", "--port", "8080", "--sweep-every", "60"]
