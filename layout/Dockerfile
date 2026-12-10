FROM node:22-bookworm-slim
WORKDIR /app
COPY layout/package*.json ./
RUN npm ci && npx playwright install --with-deps chromium
COPY layout/src ./src
ENV HOST=0.0.0.0
CMD ["node", "src/server.js"]
