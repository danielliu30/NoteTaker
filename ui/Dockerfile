# Stage 1: build the React bundle. VITE_API_URL is baked in at build time —
# it must be the URL the *browser* uses to reach the API (not the compose
# service name), so it defaults to the published host port.
FROM node:22-alpine AS build
WORKDIR /app

ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL

COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund

COPY . .
RUN npm run build

# Stage 2: serve the static bundle. Single-page app, no routing — stock
# nginx static hosting is enough.
FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
