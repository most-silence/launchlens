# -*- coding: utf-8 -*-
"""P0 评估：质量基线 + 配额基线。

从任务输出目录已有产物中提取指标，不调用任何外部 API：
- 配额基线：ASR/LLM 调用次数、各阶段耗时、按 4 小时外推
- 参数召回率：ASR 真值中的关键参数是否出现在最终报告
- 断言溯源率：报告中的数字断言能否在 ASR 原话 / 幻灯片 OCR 中找到
- 幻灯片覆盖率：slides.json 中有多少页进入主题证据

输出 evaluation.json（机器可读）与 evaluation.md（人读报告）。
"""
import json
import logging
import re
from pathlib import Path

# 数字 + 单位：汽车发布会核心参数形态
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:万元|公里|千米|米|英寸|kW|kw|千瓦|度|线|个|秒|年|%|倍)")
# ASR 口语中常见错别字/同音，做轻量归一以便匹配
_UNIT_ALIAS = {"千米": "公里", "kw": "kW", "瓦": "kW"}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _norm_number(text: str) -> str:
    s = re.sub(r"\s+", "", str(text))
    for a, b in _UNIT_ALIAS.items():
        s = s.replace(a, b)
    return s


def _extract_numeric_claims(text: str) -> set:
    return {_norm_number(m) for m in _NUM_RE.findall(text or "")}


def _load_asr_text(output_dir: Path) -> str:
    parts = []
    for path in output_dir.glob("*_asr_result.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data:
                parts.extend(str(s.get("sentence") or "") for s in item.get("transcript", []))
        except Exception:
            continue
    return "".join(parts)


def build_quota_baseline(output_dir: Path, duration_sec: float = 0.0) -> dict:
    """从 timing_report.json 提取调用次数与耗时，并按 4 小时外推。"""
    result = {
        "duration_sec": round(duration_sec, 1),
        "phases": [], "asr_requests": 0, "llm_calls": 0,
        "asr_time_sec": 0.0, "llm_time_sec": 0.0, "total_time_sec": 0.0,
        "extrapolate_4h": {},
    }
    output_dir = Path(output_dir)
    path = output_dir / "timing_report.json"
    if not path.exists():
        return result
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return result
    summary = data.get("summary") or {}
    result["total_time_sec"] = round(float(summary.get("total_elapsed") or 0), 1)
    for phase in summary.get("phases") or []:
        cat = phase.get("category")
        name = phase.get("name", "")
        row = {
            "name": name, "category": cat,
            "count": phase.get("count", 0),
            "total_sec": round(float(phase.get("total") or 0), 1),
            "avg_sec": round(float(phase.get("avg") or 0), 2),
        }
        result["phases"].append(row)
        if cat == "asr":
            result["asr_requests"] += int(phase.get("count") or 0)
            result["asr_time_sec"] += float(phase.get("total") or 0)
        elif cat == "llm":
            result["llm_calls"] += int(phase.get("count") or 0)
            result["llm_time_sec"] += float(phase.get("total") or 0)
    result["asr_time_sec"] = round(result["asr_time_sec"], 1)
    result["llm_time_sec"] = round(result["llm_time_sec"], 1)
    # 4 小时外推：ASR 请求随音频线性增长；总时长按视频时长比例外推
    if duration_sec > 0:
        factor = 4 * 3600 / duration_sec
        result["extrapolate_4h"] = {
            "factor": round(factor, 2),
            "asr_requests": int(result["asr_requests"] * factor),
            "asr_time_min": round(result["asr_time_sec"] * factor / 60, 1),
            "llm_time_min": round(result["llm_time_sec"] / 60, 1),
            "total_time_min": round(result["total_time_sec"] * factor / 60, 1),
        }
    return result


def build_quality_metrics(output_dir: Path) -> dict:
    """计算参数召回、断言溯源与幻灯片覆盖。"""
    output_dir = Path(output_dir)
    asr = _load_asr_text(output_dir)
    asr_norm = _norm_number(asr)
    slides_text = ""
    slides_path = output_dir / "slides.json"
    slides = []
    if slides_path.exists():
        try:
            slides = json.loads(slides_path.read_text(encoding="utf-8"))
            slides_text = " ".join(str(s.get("ocr_text") or "") for s in slides)
        except Exception:
            pass
    evidence_text = _norm_number(asr_norm + slides_text)

    final = _read_text(output_dir / "final_report.md")
    detailed = _read_text(output_dir / "detailed_report.md")
    report_claims = _extract_numeric_claims(final + "\n" + detailed)
    # ASR 真值参数：出现频次高、更可能是核心数据的数字断言
    asr_claims = _extract_numeric_claims(asr)
    core_claims = sorted(c for c in asr_claims if c in report_claims)

    evidence_claims = _extract_numeric_claims(evidence_text)
    traced = [c for c in report_claims if c in evidence_claims]
    recall = round(len(core_claims) / len(asr_claims), 4) if asr_claims else 0.0
    trace_rate = round(len(traced) / len(report_claims), 4) if report_claims else 0.0

    # 幻灯片覆盖：进入 theme_threads 证据的 slide 数
    slide_ids_in_evidence = set()
    themes_path = output_dir / "theme_threads.json"
    if themes_path.exists():
        try:
            for theme in json.loads(themes_path.read_text(encoding="utf-8")):
                for e in theme.get("evidence", []):
                    if e.get("type") == "slide" and e.get("path"):
                        slide_ids_in_evidence.add(e["path"])
        except Exception:
            pass
    slide_paths = {s.get("path") for s in slides if s.get("path")}

    return {
        "asr_numeric_claims": len(asr_claims),
        "report_numeric_claims": len(report_claims),
        "core_params_in_report": len(core_claims),
        "core_param_recall": recall,
        "traced_claims": len(traced),
        "assertion_trace_rate": trace_rate,
        "slides_total": len(slides),
        "slides_in_evidence": len(slide_ids_in_evidence & slide_paths),
        "slide_coverage": round(len(slide_ids_in_evidence & slide_paths) / len(slide_paths), 4) if slide_paths else 0.0,
        "sample_core_params": core_claims[:20],
        "untraced_claims": sorted(report_claims - evidence_claims)[:20],
    }


def _duration_from_asr(output_dir: Path) -> float:
    # 优先用媒体时长（ASR 末句结束时间往往早于视频结尾）
    mp = output_dir / "media_profile.json"
    if mp.exists():
        try:
            return float(json.loads(mp.read_text(encoding="utf-8")).get("duration") or 0)
        except Exception:
            pass
    for path in output_dir.glob("*_asr_result.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            transcript = data[0].get("transcript", []) if data else []
            if transcript:
                return float(transcript[-1].get("end_time") or 0)
        except Exception:
            continue
    return 0.0


def run_evaluation(output_dir: str) -> dict:
    """执行评估并把结果写入 output_dir。"""
    out = Path(output_dir)
    duration = _duration_from_asr(out)
    data = {
        "task_output": out.name,
        "quota": build_quota_baseline(out, duration),
        "quality": build_quality_metrics(out),
    }
    (out / "evaluation.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "evaluation.md").write_text(_render_markdown(data), encoding="utf-8")
    return data


def _render_markdown(data: dict) -> str:
    q, m = data["quota"], data["quality"]
    lines = [
        "# 发布会视频分析 · 质量与配额基线",
        "",
        f"任务目录：`{data['task_output']}`",
        "",
        "## 一、配额基线",
        "",
        f"- 视频时长：{q['duration_sec'] / 60:.1f} 分钟",
        f"- 总处理耗时：{q['total_time_sec'] / 60:.1f} 分钟",
        f"- ASR 请求：{q['asr_requests']} 次，累计 {q['asr_time_sec'] / 60:.1f} 分钟",
        f"- LLM 调用：{q['llm_calls']} 次，累计 {q['llm_time_sec'] / 60:.1f} 分钟",
        "",
        "| 阶段 | 类别 | 次数 | 累计秒 | 平均秒 |",
        "|---|---|---:|---:|---:|",
    ]
    for p in q["phases"]:
        lines.append(f"| {p['name']} | {p['category']} | {p['count']} | {p['total_sec']} | {p['avg_sec']} |")
    ex = q.get("extrapolate_4h") or {}
    if ex:
        lines += [
            "",
            "### 4 小时外推",
            "",
            f"- 时长倍数：{ex['factor']}x",
            f"- ASR 请求：约 {ex['asr_requests']} 次",
            f"- ASR 耗时：约 {ex['asr_time_min']} 分钟",
            f"- 总耗时：约 {ex['total_time_min']} 分钟",
        ]
    lines += [
        "",
        "## 二、质量指标",
        "",
        f"- ASR 数字断言：{m['asr_numeric_claims']} 个",
        f"- 报告数字断言：{m['report_numeric_claims']} 个",
        f"- 核心参数召回率：{m['core_param_recall'] * 100:.1f}%（{m['core_params_in_report']}/{m['asr_numeric_claims']}）",
        f"- 断言溯源率：{m['assertion_trace_rate'] * 100:.1f}%（{m['traced_claims']}/{m['report_numeric_claims']}）",
        f"- 幻灯片覆盖：{m['slide_coverage'] * 100:.1f}%（{m['slides_in_evidence']}/{m['slides_total']}）",
        "",
        "### 样本核心参数",
        "",
        "、".join(m["sample_core_params"]) or "（无）",
        "",
        "### 未能溯源的报告断言",
        "",
        "、".join(m["untraced_claims"]) or "（无）",
        "",
        "> 说明：召回率/溯源率基于数字+单位模式匹配，属自动粗筛；",
        "> 正式验收仍需人工抽检样本集。",
    ]
    return "\n".join(lines)
