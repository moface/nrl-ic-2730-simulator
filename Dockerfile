FROM python:3.11-slim
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::https::Timeout=12 update && apt-get install -y --no-install-recommends libspeexdsp1 libmp3lame0 tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY softhead/ softhead/
COPY web/ web/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN install -d -o 65532 -g 65532 /recordings
ENV SOFTHEAD_RECORDINGS=/recordings
USER 65532:65532
EXPOSE 8787
ENTRYPOINT ["python", "-m", "softhead.server"]
CMD ["--config", "/config/config.toml"]
