# -*- coding: utf-8 -*-
"""评估模块单元测试：配额提取与质量指标。"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm.evaluation import (
    build_quota_baseline, build_quality_metrics, run_evaluation
)


def test_quota_baseline():
    with tempfile.TemporaryDirectory() as d:
        timing = {
            "summary": {
                "total_elapsed": 600.0,
                "phases": [
                    {"name": "ASR段", "category": "asr", "count": 4, "total": 200.0, "avg": 50.0},
                    {"name": "LLM调用", "category": "llm", "count": 2, "total": 60.0, "avg": 30.0},
                ],
            }
        }
        with open(os.path.join(d, "timing_report.json"), "w", encoding="utf-8") as fh:
            json.dump(timing, fh, ensure_ascii=False)
        q = build_quota_baseline(d, duration_sec=600.0)
        assert q["asr_requests"] == 4 and q["llm_calls"] == 2, q
        assert q["asr_time_sec"] == 200.0, q
        ex = q["extrapolate_4h"]
        assert ex["factor"] == 24.0, ex
        assert ex["asr_requests"] == 96, ex
        print("PASS quota baseline")


def test_quality_metrics():
    with tempfile.TemporaryDirectory() as d:
        asr = {"transcript": [
            {"sentence": "续航652公里，售价19.99万元，896线激光雷达。"},
        ]}
        with open(os.path.join(d, "sample_asr_result.json"), "w", encoding="utf-8") as fh:
            json.dump([asr], fh, ensure_ascii=False)
        with open(os.path.join(d, "final_report.md"), "w", encoding="utf-8") as fh:
            fh.write("续航652公里，19.99万元。")
        slides = [{"path": "slides/s1.jpg", "ocr_text": "652公里"}]
        with open(os.path.join(d, "slides.json"), "w", encoding="utf-8") as fh:
            json.dump(slides, fh, ensure_ascii=False)
        themes = [{"evidence": [{"type": "slide", "path": "slides/s1.jpg"}]}]
        with open(os.path.join(d, "theme_threads.json"), "w", encoding="utf-8") as fh:
            json.dump(themes, fh, ensure_ascii=False)
        m = build_quality_metrics(d)
        assert m["report_numeric_claims"] >= 2, m
        assert m["traced_claims"] >= 2, m
        assert m["assertion_trace_rate"] == 1.0, m
        assert m["slide_coverage"] == 1.0, m
        print("PASS quality metrics")


def test_run_evaluation_writes_files():
    with tempfile.TemporaryDirectory() as d:
        data = run_evaluation(d)
        assert os.path.exists(os.path.join(d, "evaluation.json"))
        assert os.path.exists(os.path.join(d, "evaluation.md"))
        assert "quota" in data and "quality" in data
        print("PASS run evaluation writes files")


if __name__ == "__main__":
    test_quota_baseline()
    test_quality_metrics()
    test_run_evaluation_writes_files()
    print("ALL EVALUATION TESTS PASSED")
