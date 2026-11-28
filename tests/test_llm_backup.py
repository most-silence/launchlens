# -*- coding: utf-8 -*-
"""LLM 备用模型切换测试：主模型持续超时时自动切备用。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm import settings_store
settings_store.apply_to_config()
from backend.algorithm import llm_handler as lh

# 缩短重试等待，加速测试
lh.MAX_RETRIES = 2
lh.BASE_RETRY_DELAY = 0.01


class FakeAgent:
    built = []
    def __init__(self, system_message, model=None, **kwargs):
        self.model = model
        self.timeout = (model == "MAIN_FAIL")
        FakeAgent.built.append(model)
    def step(self, prompt):
        if self.timeout:
            raise RuntimeError("Request timed out.")
        class R:
            msg = type("M", (), {"content": "备用模型成功"})()
        return R()


def test_switch_to_backup():
    FakeAgent.built.clear()
    h = lh.LLMHandler.__new__(lh.LLMHandler)   # 绕过真实初始化
    h.model = "MAIN_FAIL"
    h.backup_model = "BACKUP_OK"
    h.backup_label = "BACKUP_OK"
    h._use_backup = False
    lh.ChatAgent = FakeAgent

    result = h._call_with_retry("sys", "prompt", "测试切换")
    assert result == "备用模型成功", result
    assert h._use_backup is True, "应已切换到备用"
    assert FakeAgent.built[0] == "MAIN_FAIL" and FakeAgent.built[-1] == "BACKUP_OK", FakeAgent.built
    print("PASS switch to backup")


def test_no_backup_raises():
    FakeAgent.built.clear()
    h = lh.LLMHandler.__new__(lh.LLMHandler)
    h.model = "MAIN_FAIL"
    h.backup_model = None
    h._use_backup = False
    lh.ChatAgent = FakeAgent
    try:
        h._call_with_retry("sys", "prompt", "测试无备用")
        assert False, "应抛出异常"
    except RuntimeError as e:
        assert "timed out" in str(e)
    print("PASS no backup raises")


if __name__ == "__main__":
    test_switch_to_backup()
    test_no_backup_raises()
    print("ALL LLM BACKUP TESTS PASSED")
