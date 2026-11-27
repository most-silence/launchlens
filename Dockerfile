FROM node:20-alpine AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

RUN pip install --no-cache-dir static-ffmpeg \
 && python -c "import static_ffmpeg; static_ffmpeg.add_paths()" \
 && ln -sf /usr/local/lib/python3.12/site-packages/static_ffmpeg/bin/linux/ffmpeg /usr/local/bin/ffmpeg \
 && ln -sf /usr/local/lib/python3.12/site-packages/static_ffmpeg/bin/linux/ffprobe /usr/local/bin/ffprobe \
 && ffmpeg -version > /dev/null

RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt ./
RUN sed -e 's/browser-cookie3>=1.4.0/browser-cookie3>=0.20.1/' \
        -e 's/modelscope\[audio\]>=1.9.0/modelscope>=1.9.0/' \
        -e '/^opencv-contrib-python>/d' \
        -e '/^opencv-python>/d' \
        requirements.txt > requirements.docker.txt \
 && printf '%s\n' "mcp<2" "opencv-contrib-python-headless>=4.8.0" "python-pptx>=1.0.0" "rapidocr-onnxruntime>=1.3.0" >> requirements.docker.txt \
 && pip install --no-cache-dir -r requirements.docker.txt \
 && pip uninstall -y opencv-python opencv-contrib-python > /dev/null 2>&1 || true \
 && pip install --no-cache-dir --no-deps --force-reinstall opencv-python-headless==5.1.0.95

COPY . .
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

EXPOSE 8000

CMD ["python", "backend/api/main.py"]
