# filepath: tests/test_push_quality_fixes_20261106.py
"""2026-11-06 推送质量审计建议的 TDD 回归用例。

覆盖 final_report.md 的 P0/P1/P2：
- P0-1 方向标签与重要性解耦
- P0-2 高分硬事件 override 与一次性链路
- P0-3 噪声识别扩展到观点/复盘/ETF/来源拼接/重复片段
- P1-1 跨源事件别名与同轮题材预算
- P1-2 溢出排序加入 actionability + 硬事件配额
- P2-1 pushed_events 落全量决策字段
- P2-2 清理重复 _candidate_sort_key
- H-3 watch_direct 例行进展公告收口
"""
import importlib.util
import os
from datetime import datetime
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_PROJECT_ROOT = Path(__file__).parent.parent


def _load_rtp():
    cwd = os.getcwd()
    try:
        spec = importlib.util.spec_from_file_location(
            "real_time_push_quality_fixes_20261106",
            _PROJECT_ROOT / "scripts" / "real_time_push.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        os.chdir(cwd)


rtp = _load_rtp()


def _empty_state():
    return {
        "version": 2,
        "seen": {},
        "pending": {},
        "pushed_events": [],
        "candidate_events": [],
        "watch_announce": [],
        "backtest_events": [],
    }


def _news(title, **kw):
    item = {
        "title": title,
        "content": str(kw.pop("content", title)),
        "source": str(kw.pop("source", "财联社电报")),
        "published_at": str(kw.pop("published_at", "2026-11-06 10:00:00")),
        "category": "news",
    }
    item.update(kw)
    return item


def _judge(**kw):
    j = {
        "push": True,
        "score": 9,
        "direction": "bullish",
        "scope": "sector",
        "sectors": ["AI算力"],
        "entities": ["英伟达"],
        "is_leader_stock": False,
        "reason": "硬事实",
        "judged": True,
    }
    j.update(kw)
    return j


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _run_round(monkeypatch, state, news_items, judge, *, watchlist=None, extra_patches=None):
    """最小 run_once mock 模板，沿用 test_push_quality_p1.py 的隔离口径。"""
    empty_tool = type("T", (), {"func": staticmethod(lambda: [])})()
    news_tool = type("T", (), {"func": staticmethod(lambda: [dict(n) for n in news_items])})()
    sent = []

    monkeypatch.setenv("RT_QUIET_HOURS", "0")
    monkeypatch.setenv("PUSHPLUS_TOKEN", "test-token")
    monkeypatch.setenv("WECOM_WEBHOOK", "")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(rtp, "get_stock_news", news_tool)
    monkeypatch.setattr(rtp, "get_market_signals", empty_tool)
    monkeypatch.setattr(rtp, "get_announcements", empty_tool)
    monkeypatch.setattr(rtp, "load_state", lambda: state)
    monkeypatch.setattr(rtp, "save_state", lambda value: None)
    monkeypatch.setattr(rtp, "dedup_news_3layer", lambda values: list(values))
    monkeypatch.setattr(rtp, "push_source_health_alerts", lambda *a, **k: None)
    monkeypatch.setattr(rtp, "load_source_health", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr(rtp, "save_source_health", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(rtp, "_load_leader_watchlist", lambda: set(watchlist or ()))
    monkeypatch.setattr(rtp, "_load_factor_state",
                        lambda: {"risk_state": "neutral", "snapshot": {}})
    monkeypatch.setattr(rtp, "_prefilter", lambda news: (0.9, True))

    def fake_judge(items, **kwargs):
        judges = judge if isinstance(judge, list) else [dict(judge) for _ in items]
        return [dict(j) for j in judges]

    monkeypatch.setattr(rtp, "_llm_judge", fake_judge)
    monkeypatch.setattr(rtp, "_send_alert_item",
                        lambda *a, **k: (sent.append(a) or {"code": 200}))
    for name, value in (extra_patches or {}).items():
        monkeypatch.setattr(rtp, name, value, raising=False)
    return rtp.run_once(dry_run=False), sent


# ============================================================
# P0-1 方向解耦
# ============================================================
def test_p0_1_high_score_macro_hard_event_not_blocked_by_mild_direction(monkeypatch):
    state = _empty_state()
    news = _news("央行宣布降准0.5个百分点", content="释放长期资金约1万亿")
    judge = _judge(direction="mildly_bullish", scope="market",
                   sectors=["宏观政策"], entities=["央行"], reason="降准硬数据")

    stats, sent = _run_round(monkeypatch, state, [news], judge)

    assert stats["pushed"] == 1
    assert len(sent) == 1
    assert state["pushed_events"][-1]["dir"] == "mildly_bullish"


def test_p0_1_low_score_soft_mild_direction_still_blocked(monkeypatch):
    state = _empty_state()
    news = _news("市场观点：白酒渠道库存或改善")
    judge = _judge(score=4, direction="mildly_bullish", scope="sector",
                   sectors=["白酒"], entities=[], reason="软观点")

    stats, sent = _run_round(monkeypatch, state, [news], judge)

    assert stats["pushed"] == 0
    assert sent == []
    assert state["candidate_events"][-1]["gate"] == "direction"


# ============================================================
# P0-2 硬事件 override
# ============================================================
def test_p0_2_high_score_hard_event_breaks_same_event_once(monkeypatch):
    state = _empty_state()
    news = _news("三星拟建泰勒二厂为AMD及英伟达生产HBM基础裸片",
                 source="财联社", content="新建工厂，服务AMD及英伟达HBM基础裸片")
    judge = _judge(score=9, direction="bullish", scope="sector",
                   sectors=["HBM", "半导体"], entities=["三星"], reason="建厂硬事实")
    sig = rtp._push_event_sig(news, judge)
    state["pushed_events"].append({
        **sig, "dir": "bullish", "t": _now_str(),
        "title": news["title"], "source": news["source"],
    })

    stats, _ = _run_round(monkeypatch, state, [news], judge)

    assert stats["pushed"] == 1
    assert state["pushed_events"][-1].get("hard_event_override") is True


def test_p0_2_same_hard_event_chain_cannot_reuse_override(monkeypatch):
    state = _empty_state()
    news = _news("三星拟建泰勒二厂为AMD及英伟达生产HBM基础裸片",
                 source="财联社", content="新建工厂，服务AMD及英伟达HBM基础裸片")
    judge = _judge(score=9, direction="bullish", scope="sector",
                   sectors=["HBM", "半导体"], entities=["三星"], reason="建厂硬事实")
    sig = rtp._push_event_sig(news, judge)
    chain = rtp._hard_event_chain_key(sig, news)
    state["pushed_events"].append({
        **sig, "dir": "bullish", "t": _now_str(),
        "title": news["title"], "source": news["source"],
        "topic_exemption": True, "topic_exemption_chain": chain,
    })

    stats, _ = _run_round(monkeypatch, state, [news], judge)

    assert stats["pushed"] == 0
    assert state["candidate_events"][-1]["gate"] == "same_event"


# ============================================================
# P0-3 噪声识别扩展
# ============================================================
def test_p0_3_noise_detectors_block_live_low_value_titles():
    judge = _judge()
    low_value_titles = [
        "美股消费电子板块走低，高通跌9.49%丨美股复盘",
        "全国融资平台数量降了九成多，什么信号",
        "阿里通义接入苹果AI引爆中国互联网资产，中概互联网ETF易方达涨6.26%",
        "新华社美国股市缘何暴跌",
        "日本央行前经济学家：12月加息或成定局，本周五日本央行前",
        "费城半导体指数日内跌4%，费城半导体指数日内跌4.50%",
        "生益科技生益科技关于股份回购进展公告",
    ]
    for title in low_value_titles:
        reason = rtp._is_noise_push(_news(title), judge, set())
        assert reason, f"低价值推送应被新噪声规则识别: {title}"


def test_p0_3_hard_events_not_killed_by_new_noise_detectors():
    judge = _judge()
    hard_titles = [
        "晚间新闻精选：央行宣布降准0.5个百分点 释放流动性",
        "美国9月CPI同比增长3%",
        "三星拟建泰勒二厂为AMD及英伟达生产HBM基础裸片",
        "天孚通信:关于收到控股股东提议回购公司股份的提示性公告",
        "中际旭创：预计1.6T、800G等高端光模块需求将保持快速增长",
    ]
    for title in hard_titles:
        assert rtp._is_noise_push(_news(title), judge, set()) == "", title


# ============================================================
# H-3 watch_direct 例行进展公告收口
# ============================================================
def test_h3_watch_direct_routine_progress_is_gated(monkeypatch):
    state = _empty_state()
    news = _news("生益科技关于股份回购进展公告", source="交易所公告")
    news["_watch_announce"] = True
    judge = _judge(push=False, score=3, direction="neutral", scope="stock",
                   sectors=[], entities=["生益科技"], reason="例行进展")

    stats, sent = _run_round(monkeypatch, state, [news], judge,
                             watchlist={"生益科技"})

    assert stats["pushed"] == 0
    assert sent == []
    assert state["candidate_events"][-1]["gate"] == "watch_direct_routine"


# ============================================================
# P1-1 别名 / 同轮预算
# ============================================================
def test_p1_1_kospi_sidecar_alias_is_same_event():
    a = {
        "dir": "bearish", "entities": ["韩国交易所"], "events": [], "numbers": [],
        "scope": "market", "sectors": ["大盘"], "source": "财联社电报", "stocks": [],
        "t": "2026-11-06 09:36:52",
        "title_norm": "财联社11月6日电韩国交易所启动SIDECAR机制暂停KOSPI程序性卖盘",
    }
    b = {
        "dir": "bearish", "entities": ["KOSPI", "韩国交易所"], "events": [], "numbers": [],
        "scope": "market", "sectors": ["亚太市场", "韩股"], "source": "第一财经", "stocks": [],
        "t": "2026-11-06 09:36:52",
        "title_norm": "韩国交易所对KOSPI指数启动侧车机制",
    }
    assert rtp._is_same_event(a, b) is True


def test_p1_1_round_topic_budget_caps_same_theme_push_burst(monkeypatch):
    state = _empty_state()
    titles = [
        "英伟达数据中心订单增长50%",
        "英伟达HBM供应偏紧",
        "英伟达AI芯片需求上修",
    ]
    news_items = [_news(t, source="财联社电报") for t in titles]
    judges = [
        _judge(score=9, direction="bullish", scope="sector",
               sectors=["AI算力"], entities=["英伟达"], reason="订单硬事实"),
        _judge(score=9, direction="bullish", scope="sector",
               sectors=["AI算力"], entities=["英伟达"], reason="供应硬事实"),
        _judge(score=9, direction="bullish", scope="sector",
               sectors=["AI算力"], entities=["英伟达"], reason="需求硬事实"),
    ]
    extra = {"_is_same_event": lambda a, b: False}

    stats, sent = _run_round(monkeypatch, state, news_items, judges, extra_patches=extra)

    assert stats["pushed"] == 2
    assert len(sent) == 2
    gates = [c.get("gate") for c in state["candidate_events"]]
    assert "round_budget" in gates


# ============================================================
# P1-2 溢出排序 / 硬事件配额
# ============================================================
def test_p1_2_sort_key_prefers_hard_number_complete_event(monkeypatch):
    monkeypatch.setattr(rtp, "_headline_quality", lambda x: int(x.get("_hq", 0)))
    hard = {
        "title": "中国移动2027年计划算力投资逾1000亿元", "content": "", "source": "新华财经",
        "_hit_signal": True, "_relevance": 0.0, "_truncated": True,
        "_hq": 0, "_pref_score": 0.10,
    }
    soft = {
        "title": "市场观点：AI板块或持续波动", "content": "", "source": "自媒体",
        "_hit_signal": True, "_relevance": 0.0, "_truncated": False,
        "_hq": 3, "_pref_score": 0.99,
    }
    assert rtp._candidate_sort_key(hard) > rtp._candidate_sort_key(soft)


def test_p1_2_hard_event_quota_reserves_overflow_slots():
    candidates = []
    for i in range(10):
        candidates.append({
            "title": f"市场观察：海外宏观叙事第{i}条", "content": "", "source": "自媒体",
            "_hit_signal": True, "_relevance": 0.0, "_truncated": False,
            "_pref_score": 0.90 - i * 0.01,
        })
    hard = []
    for i, title in enumerate([
        "中国移动2027年计划算力投资逾1000亿元",
        "三星拟建泰勒二厂为AMD及英伟达生产HBM基础裸片",
    ]):
        hard.append({
            "title": title, "content": title, "source": "财联社",
            "_hit_signal": True, "_relevance": 0.0, "_truncated": False,
            "_pref_score": 0.10 + i * 0.01,
        })
    selected = rtp._select_candidates_with_quota(candidates + hard, 10, quota=2)
    titles = {x["title"] for x in selected}
    assert all(x["title"] in titles for x in hard)


# ============================================================
# P2-1 决策字段 / P2-2 单一排序实现
# ============================================================
def test_p2_1_pushed_events_store_decision_fields(monkeypatch):
    state = _empty_state()
    news = _news("央行宣布降准0.5个百分点", content="释放长期资金约1万亿")
    judge = _judge(direction="mildly_bullish", scope="market",
                   sectors=["宏观政策"], entities=["央行"], reason="降准硬数据")

    stats, _ = _run_round(monkeypatch, state, [news], judge)

    assert stats["pushed"] == 1
    rec = state["pushed_events"][-1]
    for key in ("score", "gate", "reason", "pref_score", "relevance",
                "noise_reason", "watch_direct", "topic_exemption_chain",
                "hard_event_override"):
        assert key in rec, key
    assert rec["gate"] == "pushed"
    assert rec["score"] == 9
    assert rec["watch_direct"] is False


def test_p2_2_no_duplicate_candidate_sort_key_in_same_event_module():
    import src.rt_push.same_event as same_event
    assert not hasattr(same_event, "_candidate_sort_key")
