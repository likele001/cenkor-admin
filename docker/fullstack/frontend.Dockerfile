# Cenkor Admin · 全栈前端镜像（内置 Nginx：托管 dist + 反代 /api 到后端）
#   用法：--build-arg FRONTEND=admin-web|portal-web|developer-web
#   说明：构建目录镜像 monorepo 布局（/repo/frontend/<fe>），因为 admin-web /
#   developer-web 的 src/style.css 通过相对路径引用兄弟目录 frontend/design-tokens
FROM node:20-alpine AS build
ARG FRONTEND
# 依赖安装源：默认官方源（任意网络可构建）；国内可传 --build-arg NPM_REGISTRY=... 换镜像站
ARG NPM_REGISTRY=https://registry.npmjs.org
WORKDIR /repo/frontend/$FRONTEND
COPY frontend/$FRONTEND/package.json frontend/$FRONTEND/package-lock.json* ./
# 这里的 package-lock.json* 是「子 workspace 的」lock：monorepo 只有根 lock，
# 所以本目录一般没有 lock，实际走下面的 npm install 分支，每次按 semver 重新解析。
# 两点约束（v0.8.1 镜像构建失败后补）：
#   1) 走 install 时必须 --prefer-online：Actions 会把 /root/.npm 缓存持久化，
#      里面的 packument 可能是几天前的（vue-tsc 3.4.0 当时还没发布），
#      过期缓存会让 npm 报「No matching version found」，与 registry 实际状态不符。
#   2) devDependencies 里的构建期依赖（vue-tsc / typescript）在 package.json 里写成
#      精确版本，不允许 ^ 漂移到刚发布、依赖链尚不完整的上游版本。
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    if [ -f package-lock.json ]; then npm ci --registry="$NPM_REGISTRY"; \
    else npm install --registry="$NPM_REGISTRY" --prefer-online --no-audit --no-fund; fi

COPY frontend/$FRONTEND/ ./
# 兄弟目录：供 ../../design-tokens/tokens.css 等相对路径解析
COPY frontend/design-tokens ../design-tokens

ARG VITE_API_BASE_URL=
ARG VITE_WS_URL=
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_WS_URL=$VITE_WS_URL
RUN npm run build

FROM nginx:alpine
ARG FRONTEND
COPY docker/fullstack/nginx-app.conf /etc/nginx/conf.d/default.conf
COPY --from=build /repo/frontend/$FRONTEND/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD wget -qO- http://127.0.0.1/healthz || exit 1
