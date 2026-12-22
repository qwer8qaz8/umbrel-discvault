FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    DISCVAULT_PORT=8383

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    handbrake-cli \
    ffmpeg \
    cdparanoia \
    cd-discid \
    lsdvd \
    libbluray-bin \
    libaacs0 \
    libbdplus0 \
    eject \
    util-linux \
    libdvdread8 \
    curl \
    ca-certificates \
    tzdata \
    bzip2 \
    build-essential \
    rclone \
    && curl -fsSL https://download.videolan.org/pub/libdvdcss/1.4.3/libdvdcss-1.4.3.tar.bz2 -o /tmp/libdvdcss.tar.bz2 \
    && tar -xjf /tmp/libdvdcss.tar.bz2 -C /tmp \
    && cd /tmp/libdvdcss-1.4.3 \
    && ./configure --prefix=/usr \
    && make -j"$(nproc)" \
    && make install \
    && ldconfig \
    && rm -rf /tmp/libdvdcss* \
    && apt-get purge -y build-essential bzip2 \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

ENV PATH="/opt/venv/bin:$PATH"

COPY app/ /app/app/

RUN mkdir -p /config /staging /media /root/.config \
    && ln -sf /config/aacs /root/.config/aacs

EXPOSE 8383

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8383"]
