# The console: built once, served as static files. The same server passes /api and /health to the
# API, so the browser sees one origin and the image works under any host name.
FROM node:22-alpine AS build
WORKDIR /app/apps/web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web ./
ENV VITE_API_URL=same-origin
RUN npm run build

FROM nginx:1.30-alpine
# Alpine security fixes land before the nginx base image is rebuilt with them
RUN apk upgrade --no-cache \
    && chown -R nginx:nginx /etc/nginx/conf.d /var/cache/nginx \
    && touch /run/nginx.pid && chown nginx:nginx /run/nginx.pid
COPY infra/web.nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/apps/web/dist /usr/share/nginx/html
# where the API is, as this container reaches it
ENV API_UPSTREAM=http://api:8000 NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
USER nginx
EXPOSE 8080
