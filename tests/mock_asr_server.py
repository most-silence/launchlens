# -*- coding: utf-8 -*-
"""黑盒测试用 Mock ASR：OpenAI 兼容 /audio/transcriptions。"""
import uvicorn
from fastapi import FastAPI, File, Form, UploadFile

app = FastAPI(title="Mock ASR")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    model: str = Form("whisper-large-v3"),
    response_format: str = Form("verbose_json"),
):
    await file.read()
    return {
        "text": "欢迎来到发布会。本次车型支持零重力座椅。",
        "segments": [
            {"start": 0.0, "end": 2.0, "text": "欢迎来到发布会。"},
            {"start": 2.0, "end": 4.0, "text": "本次车型支持零重力座椅。"},
        ],
        "model": model,
        "response_format": response_format,
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8099)
