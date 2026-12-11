FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY provider.py xtream_provider.py supplemental_provider.py globo_source.py cdn_pack.py hls.py relay.py server.py ./
COPY static ./static
RUN useradd -u 10001 -m restreem && mkdir data && chown restreem:restreem data
USER restreem
ENV BIND=0.0.0.0
EXPOSE 8080
CMD ["python", "server.py"]
