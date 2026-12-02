# Build context: repository root (npm workspaces).
# The build stage outputs JS/static files, the same for every platform: build natively, reuse everywhere.
FROM --platform=$BUILDPLATFORM node:22-alpine AS build
WORKDIR /repo
COPY package.json package-lock.json tsconfig.base.json ./
COPY apps/api/package.json apps/api/
COPY apps/web/package.json apps/web/
RUN npm ci -w @talentscout/api --include-workspace-root --no-audit --no-fund
COPY apps/api apps/api
RUN npm run build -w @talentscout/api

FROM node:22-alpine AS runtime
ENV NODE_ENV=production
WORKDIR /app
# Readable by the non-root user whatever the modes were on the build machine.
COPY --chmod=a=rX,u+w package.json package-lock.json ./
COPY --chmod=a=rX,u+w apps/api/package.json apps/api/
COPY --chmod=a=rX,u+w apps/web/package.json apps/web/
# npm is only needed to install; removing it drops its bundled packages (e.g. cross-spawn CVE-2026-137199).
RUN npm ci -w @talentscout/api --omit=dev --no-audit --no-fund && npm cache clean --force \
 && rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx
COPY --from=build /repo/apps/api/dist apps/api/dist
RUN chmod -R u=rwX,go=rX apps/api/dist   # not COPY --chmod=a=rX: see services/agents/Dockerfile
USER node
EXPOSE 4000
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:4000/api/v1/health || exit 1
CMD ["node", "apps/api/dist/server.js"]
