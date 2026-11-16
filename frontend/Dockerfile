# syntax=docker/dockerfile:1
# =============================================================================
# Smart Campus Frontend - Multi-Stage Dockerfile (Node 20 LTS Alpine)
# Stages:
#   1. deps   -> deterministic install via `npm ci`
#   2. build  -> bake build-time public API URLs & compile production bundle
#   3. runner -> minimal non-root runtime serving on port 3000 with healthcheck
# =============================================================================

# -----------------------------------------------------------------------------
# Stage 1: Dependencies
# -----------------------------------------------------------------------------
FROM node:20-alpine AS deps

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

# -----------------------------------------------------------------------------
# Stage 2: Builder
# -----------------------------------------------------------------------------
FROM node:20-alpine AS build

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Public API URLs are embedded into the client bundle at build time.
# Note: Browser requests execute on the host machine, so default to localhost:8000.
ARG VITE_API_BASE_URL=http://localhost:8000
ARG NEXT_PUBLIC_API_URL=http://localhost:8000
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL} \
    NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL} \
    NEXT_TELEMETRY_DISABLED=1

RUN npm run build

# -----------------------------------------------------------------------------
# Stage 3: Production Runner (non-root)
# -----------------------------------------------------------------------------
FROM node:20-alpine AS runner

WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1

# Copy package manifests, dependencies, and compiled static assets with non-root ownership
COPY --from=deps --chown=node:node /app/node_modules ./node_modules
COPY --from=build --chown=node:node /app/dist ./dist
COPY --chown=node:node package.json vite.config.js ./

USER node

EXPOSE 3000

HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=15s \
    CMD wget -q --spider http://127.0.0.1:3000 || exit 1

CMD ["npx", "vite", "preview", "--host", "0.0.0.0", "--port", "3000"]
