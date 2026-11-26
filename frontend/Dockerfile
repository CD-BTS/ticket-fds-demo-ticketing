# ---------------------------------------------------------------
# Demo 티켓팅 웹 이미지 (#65): 프론트 정적 파일 + 리버스 프록시(nginx)
#   build   : Vite 운영 빌드. 기본값은 실제 백엔드를 쓰는 설정이다(mock 끔).
#   runtime : nginx가 정적 파일을 서빙하고 /api/를 Demo 백엔드로 넘긴다. 외부에 공개되는 유일한 컨테이너다.
# 카드 등록 API는 백엔드에 없으므로 VITE_USE_MOCK_CARDS만 true로 둔다.
# hCaptcha site key는 빌드에 넣지 않는다. 백엔드가 챌린지 응답(siteKey)으로 내려준다.
# ---------------------------------------------------------------
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts ./
COPY src src
ARG VITE_USE_MOCK_TICKETING=false
ARG VITE_USE_MOCK_BTS=false
ARG VITE_USE_MOCK_QUEUE=false
ARG VITE_USE_MOCK_CARDS=true
ARG VITE_MOCK_QR=false
# 비워 두면 같은 origin의 /api를 호출한다(nginx가 백엔드로 전달).
ARG VITE_API_BASE_URL=
ENV VITE_USE_MOCK_TICKETING=$VITE_USE_MOCK_TICKETING VITE_USE_MOCK_BTS=$VITE_USE_MOCK_BTS \
    VITE_USE_MOCK_QUEUE=$VITE_USE_MOCK_QUEUE VITE_USE_MOCK_CARDS=$VITE_USE_MOCK_CARDS \
    VITE_MOCK_QR=$VITE_MOCK_QR VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build

FROM nginx:1.27-alpine
# /etc/nginx/templates/*.template은 기동 시 환경변수(SERVER_NAME, DEMO_API_UPSTREAM)를 넣어 conf.d로 복사된다.
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
ENV SERVER_NAME=_ \
    DEMO_API_UPSTREAM=http://demo-backend:8080
EXPOSE 80 443
