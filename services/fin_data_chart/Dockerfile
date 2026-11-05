FROM node:24-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY server.mjs render.mjs ./
USER node
ENV HOST=0.0.0.0 PORT=8021
EXPOSE 8021
CMD ["node","server.mjs"]
