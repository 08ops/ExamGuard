# CPU image (any x86-64 mini PC or server). For NVIDIA GPUs use Dockerfile.gpu.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 tzdata \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && pip uninstall -y opencv-python 2>/dev/null; \
    pip install --no-cache-dir --force-reinstall --no-deps opencv-python-headless
# Bake the default models into the image so the box works without GitHub access.
WORKDIR /models
RUN python -c "from ultralytics import YOLO; [YOLO(m) for m in ('yolo11s.pt','yolo11s-pose.pt','yolo11n.pt','yolo11n-pose.pt')]"
WORKDIR /app
COPY agent ./agent
COPY tests/make_synthetic_video.py ./tools/make_synthetic_video.py
ENV EDGE_CONFIG=/app/config.yaml EDGE_DATA_DIR=/data YOLO_CONFIG_DIR=/tmp/ultralytics
ENTRYPOINT ["python", "-m", "agent", "--env-file", "/app/.env"]
CMD ["run"]
