# Frostline cold-storage CLI.
#
# The image is a tool, not a daemon: run one command per container
# against the database on the /data volume, for example
#   docker run --rm -v frostline-data:/data frostline chamber list
# The healthcheck lets orchestrators verify the database volume is
# reachable and sound between invocations.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FROSTLINE_DB=/data/frostline.db \
    FROSTLINE_LOG_LEVEL=INFO \
    FROSTLINE_LOG_FORMAT=json

WORKDIR /app

# Install the package first so source-only changes reuse the layer
# cache for the interpreter and build tooling.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --system --home-dir /data --shell /usr/sbin/nologin frostline \
    && mkdir -p /data \
    && chown frostline:frostline /data

USER frostline
VOLUME ["/data"]

# Degraded (overdue invoices, an unresolved excursion) should page a
# human, not restart-loop the container; only "down" fails the check.
HEALTHCHECK --interval=60s --timeout=10s --start-period=5s --retries=3 \
    CMD ["frostline", "health", "--exit-on", "down"]

ENTRYPOINT ["frostline"]
CMD ["--help"]
