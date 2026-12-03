FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    patch \
    less \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN git clone https://github.com/pallets/click.git /app \
    && git -C /app checkout --detach cf19179e8e2fd54c601378cec9e0d21bb12b6fb1

RUN pip install --no-cache-dir --upgrade pip pytest "flit_core>=3.11,<4" \
    && pip install --no-cache-dir --no-build-isolation --no-deps -e /app

CMD ["/bin/bash"]
