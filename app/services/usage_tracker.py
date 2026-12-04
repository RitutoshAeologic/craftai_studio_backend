import asyncio
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx
from app.core.logging import logger

# Oracle Cloud Always Free (ARM A1.Flex) Limits
OCI_FREE_EGRESS_BYTES = 10 * 1024 * 1024 * 1024 * 1024  # 10 TB / month
ALERT_THRESHOLDS = (75, 90, 95)
_STATE_FILE = Path(__file__).resolve().parent.parent.parent / "storage" / "usage_state.json"

HEAVY_ML_PATH_MARKERS = (
    "remove-bg",
    "remove-background",
    "remove-object",
    "upscale",
    "ai-expand",
    "colorize",
    "ai-background",
    "product-detail",
)


class FreeTierUsageTracker:
    """
    Lightweight, zero-DB-latency tracker for per-request egress, latency,
    heavy ML counts, and VM RAM/Disk utilization against OCI Always Free limits.
    """

    def __init__(self, state_file: Optional[Path] = _STATE_FILE) -> None:
        now = datetime.now(timezone.utc)
        self._state_file = state_file
        self._current_day = now.strftime("%Y-%m-%d")
        self._current_month = now.strftime("%Y-%m")
        self.requests_total: int = 0
        self.requests_today: int = 0
        self.heavy_ml_today: int = 0
        self.egress_bytes_month: int = 0
        self.total_latency_ms: float = 0.0
        self._fired_alerts: set[str] = set()
        self._load_state()

    def _load_state(self) -> None:
        if not self._state_file or not self._state_file.is_file():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            if data.get("month") == self._current_month:
                self.egress_bytes_month = int(data.get("egress_bytes_month", 0))
            if data.get("day") == self._current_day:
                self.requests_today = int(data.get("requests_today", 0))
                self.heavy_ml_today = int(data.get("heavy_ml_today", 0))
        except Exception as err:
            logger.debug(f"[USAGE_TRACKER] State load skipped: {err}")

    def save_state(self) -> None:
        if not self._state_file:
            return
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(
                json.dumps(
                    {
                        "month": self._current_month,
                        "day": self._current_day,
                        "egress_bytes_month": self.egress_bytes_month,
                        "requests_today": self.requests_today,
                        "heavy_ml_today": self.heavy_ml_today,
                    }
                ),
                encoding="utf-8",
            )
        except Exception as err:
            logger.debug(f"[USAGE_TRACKER] State save skipped: {err}")

    def _rollover_if_needed(self) -> None:
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")
        if day != self._current_day:
            self._current_day = day
            self.requests_today = 0
            self.heavy_ml_today = 0
            self._fired_alerts = {a for a in self._fired_alerts if not a.startswith("daily:")}
        if month != self._current_month:
            self._current_month = month
            self.egress_bytes_month = 0
            self._fired_alerts = {a for a in self._fired_alerts if not a.startswith("egress:")}

    @staticmethod
    def _get_memory_stats() -> Dict[str, Any]:
        """Reads OS RAM stats on Linux (/proc/meminfo) with safe fallback on macOS."""
        try:
            if os.path.exists("/proc/meminfo"):
                info: Dict[str, int] = {}
                with open("/proc/meminfo", "r", encoding="utf-8") as f:
                    for line in f:
                        parts = line.split(":")
                        if len(parts) == 2:
                            val = parts[1].strip().split()[0]
                            info[parts[0].strip()] = int(val) * 1024
                total = info.get("MemTotal", 0)
                avail = info.get("MemAvailable", info.get("MemFree", 0))
                used = max(0, total - avail)
                pct = round((used / total) * 100.0, 2) if total else 0.0
                return {
                    "total_mb": round(total / (1024 * 1024), 1),
                    "used_mb": round(used / (1024 * 1024), 1),
                    "pct": pct,
                }
        except Exception:
            pass
        return {"total_mb": None, "used_mb": None, "pct": None}

    @staticmethod
    def _get_disk_stats(path: str = "/") -> Dict[str, Any]:
        try:
            usage = shutil.disk_usage(path)
            pct = round((usage.used / usage.total) * 100.0, 2) if usage.total else 0.0
            return {
                "total_gb": round(usage.total / (1024**3), 2),
                "used_gb": round(usage.used / (1024**3), 2),
                "free_gb": round(usage.free / (1024**3), 2),
                "pct": pct,
            }
        except Exception:
            return {"total_gb": None, "used_gb": None, "free_gb": None, "pct": None}

    def record_request(self, path: str, response_bytes: int, latency_ms: float) -> Dict[str, Any]:
        self._rollover_if_needed()
        self.requests_total += 1
        self.requests_today += 1
        self.egress_bytes_month += max(0, response_bytes)
        self.total_latency_ms += max(0.0, latency_ms)

        lower_path = path.lower()
        if any(m in lower_path for m in HEAVY_ML_PATH_MARKERS):
            self.heavy_ml_today += 1

        egress_pct = (self.egress_bytes_month / OCI_FREE_EGRESS_BYTES) * 100.0
        self._check_threshold("egress", egress_pct, f"OCI monthly egress at {egress_pct:.2f}% ({self.egress_bytes_month / (1024**3):.3f} GB / 10 TB)")
        if self.requests_total % 20 == 0:
            self.save_state()
        return {
            "egress_pct": round(egress_pct, 6),
        }

    def _check_threshold(self, metric: str, pct: Optional[float], detail: str) -> None:
        if pct is None:
            return
        for t in ALERT_THRESHOLDS:
            key = f"{metric}:{t}"
            if pct >= t and key not in self._fired_alerts:
                self._fired_alerts.add(key)
                msg = f"[FREE_TIER_ALERT] {metric.upper()} crossed {t}% threshold — {detail}"
                if t >= 90:
                    logger.critical(msg)
                else:
                    logger.warning(msg)
                self._dispatch_webhook_async(msg)

    @staticmethod
    def _dispatch_webhook_async(message: str) -> None:
        webhook_url = (os.getenv("ALERT_WEBHOOK_URL") or "").strip()
        if not webhook_url:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_post_webhook(webhook_url, message))
        except RuntimeError:
            pass

    def get_snapshot(self) -> Dict[str, Any]:
        self._rollover_if_needed()
        mem = self._get_memory_stats()
        disk = self._get_disk_stats("/")
        egress_pct = round((self.egress_bytes_month / OCI_FREE_EGRESS_BYTES) * 100.0, 6)

        self._check_threshold("ram", mem.get("pct"), f"VM RAM at {mem.get('pct')}%")
        self._check_threshold("disk", disk.get("pct"), f"VM Disk at {disk.get('pct')}%")

        alerts: List[str] = []
        if egress_pct >= 75:
            alerts.append(f"OCI Egress at {egress_pct:.2f}% of 10 TB free limit")
        if mem.get("pct") is not None and mem["pct"] >= 75:
            alerts.append(f"RAM usage high: {mem['pct']}%")
        if disk.get("pct") is not None and disk["pct"] >= 75:
            alerts.append(f"Disk usage high: {disk['pct']}%")

        avg_latency = (
            round(self.total_latency_ms / self.requests_total, 2)
            if self.requests_total > 0
            else 0.0
        )

        return {
            "month": self._current_month,
            "day": self._current_day,
            "requests": {
                "total": self.requests_total,
                "today": self.requests_today,
                "heavy_ml_today": self.heavy_ml_today,
                "avg_latency_ms": avg_latency,
            },
            "oci_free_tier_egress": {
                "used_bytes": self.egress_bytes_month,
                "used_mb": round(self.egress_bytes_month / (1024 * 1024), 4),
                "limit_tb": 10.0,
                "used_pct": egress_pct,
            },
            "system": {
                "ram": mem,
                "disk": disk,
            },
            "alerts": alerts,
            "status": "warning" if alerts else "healthy",
        }


async def _post_webhook(url: str, message: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json={"text": message, "content": message})
    except Exception as err:
        logger.debug(f"[FREE_TIER_ALERT] Webhook delivery skipped: {err}")


usage_tracker = FreeTierUsageTracker()

