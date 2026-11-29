FROM python:3.13-alpine AS build
WORKDIR /src
COPY src/memory_reel/web ./src/memory_reel/web
COPY deploy/build_demo.py deploy/demo.js ./deploy/
COPY notices.json .
ARG APP_VERSION
ARG STAGE
RUN python deploy/build_demo.py /out --version "$APP_VERSION" --stage "$STAGE"

FROM nginx:alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /out /usr/share/nginx/html
