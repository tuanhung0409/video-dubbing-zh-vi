"""Read-only foundation view model. No project/job state is introduced here."""

from dataclasses import dataclass

from tool_translate import __version__


@dataclass(frozen=True)
class FoundationInfo:
    version: str
    title: str
    summary: str
    next_step: str


def foundation_info() -> FoundationInfo:
    return FoundationInfo(
        version=__version__,
        title="Chinese → Vietnamese",
        summary="Nền tảng ứng dụng đã sẵn sàng",
        next_step="Chọn video, chạy ASR và xem JSON sẽ được tích hợp ở các lượt tiếp theo.",
    )
