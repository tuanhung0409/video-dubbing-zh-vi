"""Bounded OpenAI-compatible chat requests, without logging provider bodies."""

import json
import queue
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tool_translate.infrastructure.router_config import RouterSettings, TranslationError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise TranslationError("TRANSLATION_CANCELLED", "Đã hủy dịch; kết quả cũ được giữ.")


class RouterClient:
    def __init__(self, settings: RouterSettings) -> None:
        self.settings = settings

    def _request(self, body: bytes) -> tuple[int, str | None, bytes]:
        request = Request(
            self.settings.base_url + "/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.settings.key.reveal(),
            },
            method="POST",
        )
        try:
            with build_opener(NoRedirect()).open(
                request, timeout=self.settings.timeout
            ) as response:
                data = response.read(2 * 1024 * 1024 + 1)
                if len(data) > 2 * 1024 * 1024:
                    raise TranslationError("TRANSLATION_RESPONSE", "Phản hồi API quá lớn.")
                return response.status, None, data
        except HTTPError as error:
            status, retry = error.code, error.headers.get("Retry-After")
            error.close()
            return status, retry, b""
        except (URLError, OSError, TimeoutError):
            raise TranslationError(
                "TRANSLATION_NETWORK", "Không kết nối được hoặc API quá thời gian; kiểm URL/mạng."
            ) from None

    def complete(self, messages: list[dict[str, str]], cancel: threading.Event) -> str:
        body = json.dumps(
            {"model": self.settings.model, "messages": messages, "stream": False},
            ensure_ascii=False,
        ).encode("utf-8")
        for attempt in range(3):
            check_cancel(cancel)
            mailbox: queue.Queue[object] = queue.Queue(maxsize=1)

            def request() -> None:
                try:
                    mailbox.put(self._request(body))
                except TranslationError as error:
                    mailbox.put(error)
                except Exception:
                    mailbox.put(
                        TranslationError(
                            "TRANSLATION_NETWORK", "Không đọc được phản hồi API; kiểm URL/mạng."
                        )
                    )

            # UI cancellation never waits for a remote server. Any in-flight request can
            # still be billed; it has no access to results/UI and cannot publish late data.
            threading.Thread(target=request, daemon=True).start()
            deadline = time.monotonic() + self.settings.timeout
            while True:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise TranslationError(
                        "TRANSLATION_TIMEOUT", "API quá thời gian; thử lại thủ công."
                    )
                try:
                    outcome = mailbox.get(timeout=0.05)
                    break
                except queue.Empty:
                    continue
            check_cancel(cancel)
            if isinstance(outcome, TranslationError):
                raise outcome
            assert isinstance(outcome, tuple)
            status, retry_after, data = outcome
            if status == 200:
                try:
                    response = json.loads(data)
                    choice = response["choices"][0]
                    content = choice["message"]["content"]
                    if choice.get("finish_reason") not in (None, "stop"):
                        raise ValueError
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError
                    return content
                except (ValueError, KeyError, IndexError, TypeError):
                    raise TranslationError(
                        "TRANSLATION_RESPONSE", "API trả dữ liệu thiếu hoặc bị cắt; thử giảm batch."
                    ) from None
            if status in {401, 403}:
                raise TranslationError(
                    "TRANSLATION_AUTH", "API từ chối key hoặc quyền truy cập model."
                )
            retryable = status == 429 or 500 <= status <= 599
            if not retryable or attempt == 2:
                raise TranslationError(
                    "TRANSLATION_HTTP", f"API trả HTTP {status}; kiểm model/URL/quota rồi thử lại."
                )
            delay = (
                min(int(retry_after), 30) if retry_after and retry_after.isdigit() else 2**attempt
            )
            if cancel.wait(delay):
                check_cancel(cancel)
        raise AssertionError("Unreachable")
