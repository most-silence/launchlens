# -*- coding: utf-8 -*-
"""自定义 ASR 并发压力测试：24 次并发转写。"""
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, "/app")

from backend.devour.asr_engine_custom import VideoDevourASRCustom


def main():
    engine = VideoDevourASRCustom(
        api_key="test-key",
        base_url="http://asr-mock:8099/v1",
        model="whisper-large-v3",
    )
    path = "/app/tests/test_video.mp4"

    def job(i):
        result = engine._transcribe_chunk(path)
        return i, len(engine.normalize_result(result, 4.0))

    ok = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(job, i) for i in range(24)]
        for future in as_completed(futures):
            i, count = future.result()
            assert count == 2, (i, count)
            ok += 1
    print(f"PASS stress: {ok}/24 concurrent transcriptions succeeded")


if __name__ == "__main__":
    main()
