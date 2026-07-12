# tinytown — build and run the web sim.
#   docker build -t tinytown .
#   docker run -p 8000:8000 tinytown            # mock mode, no key
#   docker run -p 8000:8000 -e ANTHROPIC_API_KEY=sk-... tinytown   # live LLM
FROM python:3.12-slim

WORKDIR /app

# Install deps first for better layer caching.
COPY pyproject.toml README.md ./
COPY tinytown ./tinytown
COPY static ./static
COPY villagers.yaml ./
RUN pip install --no-cache-dir .

EXPOSE 8000
ENV TINYTOWN_HOST=0.0.0.0 \
    TINYTOWN_PORT=8000 \
    TINYTOWN_DB=/data/tinytown.db

VOLUME ["/data"]
CMD ["python", "-m", "tinytown"]
