# syntax=docker/dockerfile:1
#
# Multi-target image for the Auctus v2 backend. One Dockerfile, two images:
#
#   docker build --target backend -t auctus-v2-backend .   # FastAPI server (default)
#   docker build --target worker  -t auctus-v2-worker  .   # ARQ ingestion worker
#
# Both share the `base` stage (dependencies, embedding model, application code);
# the worker additionally bakes in AutoDDG. `backend` is the LAST stage so that a
# plain `docker build .` (no --target) still produces the API server image.

# ---------------------------------------------------------------------------
# base: shared dependencies, embedding model and application source
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS base

# Container-friendly Python defaults: no .pyc files, unbuffered stdout/stderr,
# and no pip cache baked into image layers. HF_HOME pins the Hugging Face cache
# to a fixed path so the model baked in below is found at runtime regardless of
# which user the container runs as.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf-cache

WORKDIR /app

# System dependencies:
#   build-essential - compile Python packages that ship without a manylinux wheel
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

# Unprivileged runtime user (created early so later layers can chown to it).
RUN useradd --create-home --uid 10001 appuser

# Install the CPU-only build of PyTorch FIRST, from PyTorch's dedicated CPU wheel
# index. torch is only pulled in transitively (via sentence-transformers, to embed
# search queries) and runs on CPU here, so installing the +cpu build up front stops
# the default PyPI wheel from dragging in the ~6 GB NVIDIA CUDA runtime. The later
# requirements install then sees torch already satisfied and skips it.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

# Install the remaining Python dependencies. Kept after the torch layer so both
# stay cached until their respective inputs change.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Bake the embedding model (used by api/search.py and storage/arq_worker.py) into
# the image so pods don't download it from Hugging Face on every start. The cache
# is owned by appuser so huggingface-hub can still write lock/ref files at runtime.
RUN python3 -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')" \
    && chown -R appuser:appuser "$HF_HOME"

# Copy the application source.
COPY --chown=appuser:appuser . .

# atlas-profiler writes into ./output (relative to the working directory) on
# every run. /app itself is root-owned, so pre-create the folder for appuser;
# otherwise profiling fails with "Permission denied: 'output'".
RUN mkdir -p /app/output && chown appuser:appuser /app/output

# ---------------------------------------------------------------------------
# worker: ARQ ingestion worker with AutoDDG baked in
# ---------------------------------------------------------------------------
FROM base AS worker

# AutoDDG is only needed by the worker and is installed here rather than in
# requirements.txt: it requires numpy>=2.2.2, which conflicts with the Intel-macOS
# numpy<2 pin that requirements.txt carries for local development (that pin is a
# no-op in this Linux image). Installing at build time, not at container start,
# means the worker never needs root or network access to PyPI at runtime.
RUN pip install --no-cache-dir autoddg==0.2.0

# StraTyper: the semantic types of columns, run as a batch over the catalog by
# run_stratyper.py (the "stratyper" Kubernetes Job uses this image). Installed
# here for the same reasons as AutoDDG. Without its dependency list
# (--no-deps): stratyper 0.1.0 caps openai and pandas below 3, a precaution
# from its packaging, while this image has openai 3 (via AutoDDG) and pandas 3;
# downgrading them would change AutoDDG's environment. Everything else it needs
# is already installed (torch, sentence-transformers, nltk, portkey-ai, ...)
# except json-repair.
RUN pip install --no-cache-dir --no-deps stratyper==0.1.0 \
    && pip install --no-cache-dir "json-repair>=0.25"

# atlas-profiler's geo classifier downloads its model (from nyu.box.com) on first
# use when the package's bundled profiler/model/ folder is empty. Download it into
# that folder at build time so the worker never fetches it at runtime; GeoClassifier
# checks the package folder first, regardless of which user runs it.
RUN python3 -c "import os, profiler; from profiler.spatial import download_geo_model; download_geo_model(os.path.join(os.path.dirname(profiler.__file__), 'model'))"

USER appuser

CMD ["arq", "storage.arq_worker.WorkerSettings"]

# ---------------------------------------------------------------------------
# backend: FastAPI server (default target)
# ---------------------------------------------------------------------------
FROM base AS backend

USER appuser

EXPOSE 8000

# Container-level liveness check. Kubernetes will use its own probes, but this
# keeps `docker`/Compose health reporting accurate. Hits "/" which returns 200
# without depending on OpenSearch being reachable.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/').status==200 else 1)"

# Production ASGI server (uvicorn[standard] is declared in requirements.txt).
# --proxy-headers / --forwarded-allow-ips let it sit correctly behind the
# HSRN Kubernetes ingress.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
