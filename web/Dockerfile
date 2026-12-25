# Image de production du back-office ClaimPilot.
#   docker build -t claimpilot-web web/
# Variable requise à l'exécution : CLAIMPILOT_API_URL (URL interne de l'API).
FROM node:24-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build && npm prune --omit=dev

FROM node:24-slim
ENV NODE_ENV=production
WORKDIR /app
COPY --from=build --chown=node:node /app ./
USER node
EXPOSE 3000
CMD ["npm", "run", "start"]
