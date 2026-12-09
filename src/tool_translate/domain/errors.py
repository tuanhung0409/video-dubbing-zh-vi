"""Stable pipeline errors/warnings. No exception/request/body values are echoed."""

from dataclasses import dataclass

from tool_translate.domain.models import ErrorInfo, Stage


@dataclass(frozen=True)
class ErrorDefinition:
    message: str
    retryable: bool
    recovery: str


ERRORS = {
    "ASR_ALIGNMENT": ErrorDefinition(
        "Alignment chữ/từ không hợp lệ.", False, "Kiểm raw/model; không dùng cue VAD thay thế."
    ),
    "INPUT_INVALID": ErrorDefinition("Dữ liệu đầu vào không hợp lệ.", False, "Sửa đầu vào."),
    "MEDIA_INVALID": ErrorDefinition("Không đọc được media.", False, "Kiểm file/audio stream."),
    "MODEL_MISSING": ErrorDefinition("Thiếu model đã cấu hình.", False, "Cài đúng model/revision."),
    "DEVICE_UNAVAILABLE": ErrorDefinition(
        "Thiếu thiết bị xử lý đã cấu hình.", False, "Kiểm GPU/runtime."
    ),
    "OUT_OF_MEMORY": ErrorDefinition(
        "Không đủ bộ nhớ cho tác vụ.", False, "Giải phóng RAM/VRAM rồi tạo job mới."
    ),
    "API_AUTH": ErrorDefinition(
        "Thông tin xác thực API không hợp lệ.", False, "Kiểm credential ngoài project."
    ),
    "API_PAYLOAD": ErrorDefinition(
        "Kết quả API không đúng hợp đồng.", False, "Kiểm adapter/model."
    ),
    "API_TIMEOUT": ErrorDefinition(
        "API hết thời gian chờ; có thể đã tính phí.", True, "Retry có hạn mức."
    ),
    "API_RATE_LIMIT": ErrorDefinition(
        "API đang giới hạn lượt gọi.", True, "Tôn trọng Retry-After/hạn mức."
    ),
    "API_UNAVAILABLE": ErrorDefinition(
        "API tạm thời không khả dụng.", True, "Retry có backoff/hạn mức."
    ),
    "WORKER_FAILED": ErrorDefinition(
        "Worker xử lý thất bại.", False, "Kiểm log an toàn rồi tạo job mới."
    ),
    "STORAGE_FAILED": ErrorDefinition(
        "Không ghi được artifact/checkpoint.", False, "Kiểm dung lượng/quyền."
    ),
    "INTERNAL_ERROR": ErrorDefinition("Tác vụ gặp lỗi nội bộ.", False, "Kiểm log an toàn."),
}

WARNINGS = {
    "CUE_SPLIT_REVIEW": "Cụm được tách theo giới hạn độ dài/thời lượng; cần kiểm khả năng đọc.",
    "NONLEXICAL_ASR_REGION": "Model không tạo chữ/số hợp lệ cho một vùng; raw vẫn được giữ.",
    "CTC_TIMING_REVIEW": "Biên CTC và transcript cần nghe kiểm lại.",
    "SHORT_CUE_REVIEW": "Cụm thoại ngắn; cần kiểm khả năng đọc.",
    "LONG_TOKEN_REVIEW": "Một token dài không thể tách bằng timing đã có.",
    "CTC_END_CLAMPED": "Biên cuối CTC được clamp theo audio, raw vẫn giữ nguyên.",
    "NO_SPEECH": "Không có transcript thoại hợp lệ; kiểm lại audio/nguồn.",
    "VAD_REGION_REVIEW": "Biên vùng VAD cần kiểm lại.",
    "CHECK_SHORT": "Cần nghe lại khoảng nghỉ/lời ngắn.",
    "CHECK_FAST": "Cần nghe lại tốc độ lời đọc.",
    "BLOCKED_TIMING": "Lời đọc chưa nằm trong slot nguồn.",
    "STALE_RESULT": "Kết quả đã cũ so với dữ liệu hiện tại.",
    "OPTIONAL_TASK_FAILED": "Tác vụ tùy chọn thất bại; kiểm đầu ra bị thiếu.",
}
BLOCKING_WARNINGS = frozenset({"NO_SPEECH", "BLOCKED_TIMING", "STALE_RESULT"})


def make_error(code: str, stage: Stage, segment_id: str | None = None) -> ErrorInfo:
    if code not in ERRORS:
        code = "INTERNAL_ERROR"
    definition = ERRORS[code]
    return ErrorInfo(
        code=code,
        stage=stage,
        segment_id=segment_id,
        retryable=definition.retryable,
        safe_message=definition.message,
        technical_detail=None,
    )
