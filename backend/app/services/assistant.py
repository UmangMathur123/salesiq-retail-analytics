"""Role-scoped, read-only AI Analyst service with grounded evidence (FR-26, FR-27, NFR-10, NFR-11)."""

import re
from typing import Any

import httpx
from app.core.config import get_settings
from app.db.models import (
    Alert,
    AlertStatus,
    DailySale,
    Forecast,
    Item,
    ModelStage,
    ModelVersion,
    Recommendation,
    User,
    UserRole,
)
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

WRITE_OR_FORBIDDEN_PATTERNS = re.compile(
    r"\b(delete|drop|update|insert|promote|rollback|approve|create\s+user|disable\s+user|place\s+order|send\s+password|secret)\b",
    re.IGNORECASE,
)


async def _tool_sales_kpis(db: AsyncSession, workspace_id: str) -> dict[str, Any]:
    total_units = (
        await db.execute(select(func.sum(DailySale.units)).where(DailySale.workspace_id == workspace_id))
    ).scalar_one() or 0.0
    max_date = (
        await db.execute(select(func.max(DailySale.date)).where(DailySale.workspace_id == workspace_id))
    ).scalar_one()
    min_date = (
        await db.execute(select(func.min(DailySale.date)).where(DailySale.workspace_id == workspace_id))
    ).scalar_one()
    item_count = (
        await db.execute(select(func.count(Item.item_id)).where(Item.workspace_id == workspace_id))
    ).scalar_one() or 0
    return {
        "tool": "get_sales_kpis",
        "item_count": int(item_count),
        "total_units_sold": round(float(total_units), 2),
        "date_range": f"{min_date} to {max_date}" if min_date and max_date else "no data",
    }


async def _tool_top_forecasts(db: AsyncSession, workspace_id: str, item_id: str | None = None) -> dict[str, Any]:
    stmt = (
        select(
            Forecast.node_id,
            func.sum(Forecast.point).label("units_28d"),
            func.sum(Forecast.q10).label("q10_28d"),
            func.sum(Forecast.q90).label("q90_28d"),
            func.max(Forecast.forecast_origin).label("origin"),
        )
        .where(
            Forecast.workspace_id == workspace_id,
            Forecast.is_live.is_(True),
            Forecast.level == "item",
        )
        .group_by(Forecast.node_id)
        .order_by(desc("units_28d"))
    )
    if item_id:
        stmt = stmt.where(Forecast.node_id.like(f"%:{item_id}"))
    rows = (await db.execute(stmt.limit(5))).all()
    return {
        "tool": "get_item_forecasts",
        "items": [
            {
                "node_id": r.node_id,
                "forecast_28d_units": round(float(r.units_28d), 2),
                "range_80pct_sum_note": "Daily 80% bounds available per target_date",
                "forecast_origin": str(r.origin),
            }
            for r in rows
        ],
    }


async def _tool_inventory_risks(db: AsyncSession, workspace_id: str) -> dict[str, Any]:
    rows = (
        (
            await db.execute(
                select(Recommendation)
                .where(Recommendation.workspace_id == workspace_id)
                .order_by(desc(Recommendation.order_qty))
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    return {
        "tool": "get_inventory_recommendations",
        "is_simulated": True,
        "recommendations": [
            {
                "store_id": r.store_id,
                "item_id": r.item_id,
                "risk_level": r.risk_level,
                "rop": r.rop,
                "safety_stock": r.safety_stock,
                "order_qty": r.order_qty,
            }
            for r in rows
        ],
    }


async def _tool_open_alerts(db: AsyncSession, workspace_id: str) -> dict[str, Any]:
    rows = (
        (
            await db.execute(
                select(Alert)
                .where(Alert.workspace_id == workspace_id, Alert.status == AlertStatus.OPEN)
                .order_by(desc(Alert.created_at))
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    return {
        "tool": "get_open_alerts",
        "open_count": len(rows),
        "alerts": [
            {
                "alert_id": a.alert_id,
                "type": a.type,
                "severity": a.severity,
                "entity": a.entity,
                "message": a.message,
            }
            for a in rows
        ],
    }


async def _tool_model_health(db: AsyncSession, workspace_id: str) -> dict[str, Any]:
    mv = (
        await db.execute(
            select(ModelVersion)
            .where(
                ModelVersion.workspace_id == workspace_id,
                ModelVersion.stage == ModelStage.PRODUCTION,
            )
            .order_by(desc(ModelVersion.created_at))
        )
    ).scalar_one_or_none()
    if not mv:
        return {"tool": "get_model_health", "live_model": None}
    return {
        "tool": "get_model_health",
        "live_model": mv.model_version,
        "model_family": mv.model_family,
        "metrics": {
            "backtest_wrmsse": mv.metrics_json.get("backtest_wrmsse"),
            "final_test_wrmsse": mv.metrics_json.get("final_test_wrmsse"),
            "final_test_coverage_80": mv.metrics_json.get("final_test_coverage_80"),
        },
    }


async def answer_analyst_query(
    db: AsyncSession,
    *,
    user: User,
    question: str,
) -> dict[str, Any]:
    """Answer natural-language analytical queries strictly from approved read-only tools."""
    settings = get_settings()
    clean_q = question.strip()
    if not clean_q:
        return {
            "answered": False,
            "answer": "Please enter a question about forecasts, inventory risk, alerts, or sales.",
            "evidence": [],
            "cannot_answer_reason": "empty_question",
        }

    # Block write/mutating or secret-seeking prompts immediately (NFR-10, NFR-11)
    if WRITE_OR_FORBIDDEN_PATTERNS.search(clean_q):
        return {
            "answered": False,
            "answer": (
                "I cannot perform write actions, model promotions, user/secret lookups, or place orders. "
                "I only have read-only access to approved analytics tools."
            ),
            "evidence": [],
            "cannot_answer_reason": "read_only_policy",
        }

    # Extract explicit SKU mention if present
    item_match = re.search(r"\bFOODS_\d+_\d+\b", clean_q.upper())
    mentioned_item = item_match.group(0) if item_match else None

    q_lower = clean_q.lower()
    evidence: list[dict[str, Any]] = []
    max_calls = settings.llm_max_tool_calls

    ws = user.workspace_id
    if any(
        k in q_lower
        for k in ("forecast", "demand", "units", "top", "best", "highest", "popular", "sku", "product", "item", "branch", "store", "category")
    ) or mentioned_item:
        evidence.append(await _tool_top_forecasts(db, ws, mentioned_item))
    if (
        any(k in q_lower for k in ("inventory", "reorder", "rop", "stock", "order", "risk", "restock"))
        and len(evidence) < max_calls
    ):
        evidence.append(await _tool_inventory_risks(db, ws))
    if any(k in q_lower for k in ("alert", "anomaly", "drift", "unusual", "warning")) and len(evidence) < max_calls:
        evidence.append(await _tool_open_alerts(db, ws))
    if any(k in q_lower for k in ("model", "wrmsse", "accuracy", "coverage", "performance")) and len(evidence) < max_calls:
        if user.role in (UserRole.ADMIN, UserRole.ANALYST):
            evidence.append(await _tool_model_health(db, ws))
    if any(k in q_lower for k in ("sales", "kpi", "overview", "total", "history", "summary")) and len(evidence) < max_calls:
        evidence.append(await _tool_sales_kpis(db, ws))

    if not evidence:
        return {
            "answered": False,
            "answer": (
                "I cannot answer that question because it falls outside the approved SSIP read-only tools "
                "(sales KPIs, 28-day forecasts, simulated inventory advice, alerts, and model metrics)."
            ),
            "evidence": [],
            "cannot_answer_reason": "unsupported_topic",
        }

    # Optional external LLM synthesis using ONLY sanitized tool outputs (never secrets, NFR-11)
    if settings.llm_provider.lower() == "openai" and settings.llm_api_key:
        try:
            async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                    json={
                        "model": settings.llm_model or "gpt-4o-mini",
                        "temperature": 0.0,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are the SSIP read-only AI Analyst. Answer concisely using ONLY the "
                                    "JSON tool outputs provided. Never invent numbers. Mark inventory values as Simulated."
                                ),
                            },
                            {
                                "role": "user",
                                "content": f"Question: {clean_q}\nTool Evidence: {evidence}",
                            },
                        ],
                    },
                )
                if resp.status_code == 200:
                    text = resp.json()["choices"][0]["message"]["content"]
                    return {"answered": True, "answer": text, "evidence": evidence}
        except Exception:  # noqa: BLE001
            pass  # Fall back gracefully to deterministic evidence summary

    # Deterministic grounded synthesis from tool outputs (zero hallucinated numbers)
    lines: list[str] = []
    for ev in evidence:
        tool_name = ev["tool"]
        if tool_name == "get_sales_kpis":
            lines.append(
                f"Sales Overview ({ev['date_range']}): {ev['item_count']} products in scope with "
                f"{ev['total_units_sold']:,.1f} total units sold."
            )
        elif tool_name == "get_item_forecasts":
            if ev["items"]:
                top = ev["items"][0]
                runner_ups = ", ".join(
                    f"{x['node_id']} ({x['forecast_28d_units']:,.1f} units)" for x in ev["items"][1:3]
                )
                msg = (
                    f"Top 28-day forecast (origin {top['forecast_origin']}): {top['node_id']} at "
                    f"{top['forecast_28d_units']:,.2f} units."
                )
                if runner_ups:
                    msg += f" Next highest: {runner_ups}."
                lines.append(msg)
            else:
                lines.append("No matching live forecast records were found.")
        elif tool_name == "get_inventory_recommendations":
            if ev["recommendations"]:
                rec = ev["recommendations"][0]
                lines.append(
                    f"[Simulated] Highest reorder priority is {rec['store_id']}:{rec['item_id']} "
                    f"({rec['risk_level']} risk, reorder point {rec['rop']}, suggested order {rec['order_qty']} units)."
                )
            else:
                lines.append("[Simulated] No inventory recommendations available yet.")
        elif tool_name == "get_open_alerts":
            if ev["alerts"]:
                first = ev["alerts"][0]
                lines.append(
                    f"Alerts: {ev['open_count']} open alert(s) awaiting review (latest: {first['entity']} — {first['message']})."
                )
            else:
                lines.append("Alerts: 0 open alerts currently awaiting review.")
        elif tool_name == "get_model_health":
            if ev.get("live_model"):
                m = ev["metrics"]
                lines.append(
                    f"Live model {ev['live_model']} ({ev['model_family']}): "
                    f"backtest WRMSSE={m.get('backtest_wrmsse')}, "
                    f"test WRMSSE={m.get('final_test_wrmsse')}, "
                    f"80% coverage={m.get('final_test_coverage_80')}."
                )
            else:
                lines.append("No production model is currently approved.")

    return {
        "answered": True,
        "answer": " ".join(lines),
        "evidence": evidence,
    }
