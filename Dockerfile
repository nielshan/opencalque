FROM node:22
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-numpy python3-scipy python3-contourpy python3-reportlab python3-pypdf && rm -rf /var/lib/apt/lists/*
RUN corepack enable && corepack prepare pnpm@9 --activate
WORKDIR /app
CMD ["sh","-c","pnpm install && pnpm dev:web --host 0.0.0.0"]