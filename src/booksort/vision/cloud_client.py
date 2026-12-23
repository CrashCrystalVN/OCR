# -*- coding: utf-8 -*-
"""Client hướng đối tượng cho Cloud Vision AI (OpenRouter / Gemini) tích hợp Circuit Breaker."""

import time

from booksort.core.circuit_breaker import CloudCircuitBreaker


class CloudVisionClient:
    """
    Bao bọc hàm gọi Cloud Vision thành đối tượng có trạng thái cô lập:
      - Tích hợp CloudCircuitBreaker (chống treo băng tải khi mạng/quota lỗi).
      - Tự đo thời gian thực thi (t2_ms) và gắn nhãn tầng T2_CLOUD.
      - Hỗ trợ inject `classify_fn` / `prewarm_fn` để kiểm thử không cần mạng.
    """

    def __init__(
        self,
        provider: str = "openrouter",
        api_key: str = "",
        model: str = "",
        timeout: float = 6.0,
        circuit_breaker: CloudCircuitBreaker = None,
        classify_fn=None,
        prewarm_fn=None,
    ):
        self.provider = str(provider or "openrouter").strip().lower()
        self.api_key = str(api_key or "").strip()
        self.model = str(model or "").strip()
        self.timeout = max(1.0, float(timeout or 6.0))
        self.circuit_breaker = circuit_breaker or CloudCircuitBreaker(
            failure_threshold=2, cooldown_sec=60.0
        )
        self._classify_fn = classify_fn
        self._prewarm_fn = prewarm_fn

    def prewarm(self) -> bool:
        try:
            if self._prewarm_fn is not None:
                self._prewarm_fn(self.api_key, self.model)
                return True
            from booksort.vision import gemini_vision as gv

            if self.provider == "openrouter":
                gv.prewarm_openrouter_connection(api_key=self.api_key, model_name=self.model)
            else:
                gv.prewarm_gemini_connection()
            return True
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            return False

    def classify(self, frame, **kwargs) -> dict:
        if not self.circuit_breaker.allow_request():
            return {
                "ok": False,
                "error": "circuit_open",
                "tier_hit": "T2_CLOUD",
                "t2_ms": 0,
                "circuit": self.circuit_breaker.snapshot(),
            }

        t0 = time.perf_counter()
        try:
            if self._classify_fn is not None:
                res = self._classify_fn(
                    frame,
                    api_key=self.api_key,
                    model=self.model,
                    timeout=self.timeout,
                    **kwargs,
                )
            else:
                from booksort.vision import gemini_vision as gv

                if self.provider == "openrouter":
                    res = gv.classify_image_with_openrouter(
                        frame,
                        api_key=self.api_key,
                        model_name=self.model or gv.DEFAULT_OPENROUTER_MODEL,
                        timeout=self.timeout,
                        **kwargs,
                    )
                else:
                    res = gv.classify_image_with_gemini(
                        frame,
                        api_key=self.api_key,
                        model_name=self.model or gv.DEFAULT_GEMINI_MODEL,
                        timeout=self.timeout,
                        **kwargs,
                    )

            elapsed_ms = max(0, int(round((time.perf_counter() - t0) * 1000)))
            out = dict(res) if isinstance(res, dict) else {"ok": False, "error": "invalid_response"}
            is_ok = bool(out.get("ok")) or (not out.get("error") and bool(out.get("bin")))
            if is_ok:
                self.circuit_breaker.record_success()
            else:
                self.circuit_breaker.record_failure(str(out.get("error") or "classify_failed"))
            out.setdefault("tier_hit", "T2_CLOUD")
            out["t2_ms"] = elapsed_ms
            return out
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
            elapsed_ms = max(0, int(round((time.perf_counter() - t0) * 1000)))
            self.circuit_breaker.record_failure(str(e))
            return {
                "ok": False,
                "error": str(e),
                "tier_hit": "T2_CLOUD",
                "t2_ms": elapsed_ms,
                "circuit": self.circuit_breaker.snapshot(),
            }

    def status(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "has_key": bool(self.api_key),
            "circuit": self.circuit_breaker.snapshot(),
        }
