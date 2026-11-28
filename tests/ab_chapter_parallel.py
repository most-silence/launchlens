# -*- coding: utf-8 -*-
"""详细报告章节级并行 A/B：验证输出一致 + 测速（mock LLM）。"""
import os, sys, json, time, tempfile, threading
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm import settings_store
settings_store.apply_to_config()

# mock LLM：每次调用固定 sleep 0.3s，返回可预测内容
import outline_handler as oh
from backend.algorithm.llm_handler import LLMHandler
CALLS = []
LOCK = threading.Lock()
def fake_get_response(self, prompt, system_message=None):
    with LOCK:
        n = len(CALLS)
        CALLS.append(n)
    time.sleep(0.3)
    # 返回带章节标记的稳定内容；复制若干行模拟真实报告
    return "参数示例 19.99万元 652公里\n" * 3
LLMHandler.get_response = fake_get_response
oh._build_mindmap = lambda llm, outline: ""

def build_fixture(d):
    outline = "# 测试发布会\n\n## 章节A\n\n![关键帧: 章节A](keyframes/a.jpg)\n\n## 章节B\n\n## 章节C\n\n## 章节D\n"
    op = os.path.join(d, "detailed_outline.md")
    open(op, "w", encoding="utf-8").write(outline)
    dialogue = [{"text": f"第{i}句原文内容", "start": i*10, "end": i*10+9} for i in range(40)]
    matched = {}
    for j, h in enumerate(["章节A","章节B","章节C","章节D"]):
        matched[h] = [{"text": c["text"], "start": c["start"], "end": c["end"],
                       "sentences": [{"start": c["start"], "text": c["text"]}]}
                      for c in dialogue[j*10:(j+1)*10]]
    return op, dialogue, matched

def run(parallel, d):
    CALLS.clear()
    oh.CHAPTER_PARALLEL = parallel
    op, dialogue, matched = build_fixture(d)
    t = time.time()
    out = oh.generate_detailed_report(op, d, education_level="高中",
        headings_with_level=[(2,h) for h in ["章节A","章节B","章节C","章节D"]],
        matched_data=matched, dialogue=dialogue)
    elapsed = time.time() - t
    content = open(out, encoding="utf-8").read()
    return elapsed, content

with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
    t1, c1 = run(1, d1)
    t2, c2 = run(4, d2)
    print(f"串行 CHAPTER_PARALLEL=1: {t1:.2f}s")
    print(f"并发 CHAPTER_PARALLEL=4: {t2:.2f}s")
    print(f"加速比: {t1/t2:.2f}x")
    print(f"输出完全一致: {c1 == c2}")
    if c1 != c2:
        import difflib
        print("差异:", "".join(list(difflib.unified_diff(c1.splitlines(True), c2.splitlines(True)))[:20]))
    assert c1 == c2, "并行改变了输出内容"
    assert t2 < t1 * 0.8, "并发未带来明显加速"
    print("PASS chapter parallel A/B")
