# Build from the opensource/ directory:  docker build -f selfhost/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY packages ./packages
COPY selfhost ./selfhost
RUN pip install \
      ./packages/invstbot-contracts \
      ./packages/invstbot-toolbus \
      "./packages/invstbot-harness[openai]" \
      "./selfhost[postgres]" \
 && useradd --system --uid 10001 --home /data invstbot \
 && mkdir -p /data && chown invstbot /data

USER invstbot
WORKDIR /data
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').status == 200 else 1)"
CMD ["invstbot-selfhost", "serve", "--host", "0.0.0.0", "--port", "8000"]
