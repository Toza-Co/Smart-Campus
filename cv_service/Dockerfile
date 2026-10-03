# syntax=docker/dockerfile:1
# =============================================================================
# Smart Campus CV Worker - headless OpenCV / YOLO inference image
# =============================================================================
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/cvuser \
    YOLO_CONFIG_DIR=/home/cvuser/.config/Ultralytics \
    TORCH_HOME=/home/cvuser/.cache/torch \
    MPLCONFIGDIR=/home/cvuser/.config/matplotlib

# Headless runtime libraries for OpenCV / NumPy / PyTorch (OpenMP) / video I/O
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libgomp1 \
        libsm6 \
        libxext6 \
        libxrender-dev \
        ffmpeg \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .

# 1) Install CPU-only PyTorch first. Otherwise ultralytics pulls the default
#    CUDA build from PyPI, adding several GB of unused NVIDIA libraries.
# 2) Install the service requirements.
# 3) ultralytics depends on the GUI `opencv-python`, which overwrites the
#    headless cv2 module and then fails at import time with
#    "libGL.so.1: cannot open shared object file". Swap it back to headless.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y opencv-python \
    && pip install --no-cache-dir --force-reinstall --no-deps opencv-python-headless

# Non-root runtime user with writable model/config cache directories
RUN groupadd --system --gid 1001 cvgroup \
    && useradd --system --uid 1001 --gid cvgroup --create-home --home-dir /home/cvuser --shell /usr/sbin/nologin cvuser \
    && mkdir -p /home/cvuser/.config/Ultralytics /home/cvuser/.config/matplotlib /home/cvuser/.cache/torch \
    && chown -R cvuser:cvgroup /home/cvuser /app

COPY --chown=cvuser:cvgroup . /app

USER cvuser

CMD ["python", "-m", "src.main"]
