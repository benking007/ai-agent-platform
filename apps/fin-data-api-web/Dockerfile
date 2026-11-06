FROM node:24-bookworm-slim AS portal
WORKDIR /web
COPY apps/fin-data-api-web/package*.json ./
RUN npm ci
COPY apps/fin-data-api-web ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY services/fin_data_compat/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home platform
COPY services/fin_data_compat/compat ./compat
COPY services/fin_data_compat/contracts ./contracts
COPY services/fin_data_compat/scripts ./scripts
COPY --from=portal /web/dist ./web
RUN mkdir data /runtime && chown platform:platform data /runtime
USER platform
ENV COMPAT_WEB_DIST=/app/web
EXPOSE 8020
CMD ["uvicorn","compat.main:app","--host","0.0.0.0","--port","8020","--limit-concurrency","128","--timeout-graceful-shutdown","20"]
