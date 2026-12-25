FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY api/requirements.txt api/requirements.txt
RUN pip install -r api/requirements.txt
COPY api/app /app/app
# The api (`uvicorn app2.main:app`); app/ holds the helper modules it imports.
COPY api/app2 /app/app2
COPY config /app/config
# Shown in /api/openapi.json; CI passes the release tag, or the branch and commit.
ARG APP_VERSION
ENV APP_VERSION=$APP_VERSION
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/api/health', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app2.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers"]
