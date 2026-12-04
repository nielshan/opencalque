FROM node:22
RUN corepack enable && corepack prepare pnpm@9 --activate
WORKDIR /app
CMD ["sh","-c","pnpm install && pnpm dev:web --host 0.0.0.0"]