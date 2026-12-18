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
    eject \
    util-linux \
    libdvdread8 \
    curl \
    ca-certificates \
    build-essential \
    git \
    autoconf \
    automake \
    libtool \
    pkg-config \
    rclone \
    && git clone --depth 1 https://code.videolan.org/videolan/libdvdcss.git /tmp/libdvdcss \
    && cd /tmp/libdvdcss \
    && autoreconf -i \
    && ./configure --prefix=/usr \
    && make -j"$(nproc)" \
    && make install \
    && ldconfig \
    && rm -rf /tmp/libdvdcss \
    && apt-get purge -y build-essential git autoconf automake libtool pkg-config \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

ENV PATH="/opt/venv/bin:$PATH"

COPY app/ /app/app/

RUN mkdir -p /config /staging /media

EXPOSE 8383

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8383"]
