# FEEDBACK TRACKER — Tổng hợp góp ý giảng viên (`feat/teacher-feedback`)

> Theo dõi toàn bộ các hạng mục chỉnh sửa theo góp ý của giảng viên (nguồn tham chiếu: `Mô hình AI.txt` — lưu ngoài workspace và được đối chiếu từng đợt trên nhánh `feat/teacher-feedback`, gốc `main` tại `cfdb32f`).

---

## 1. Bảng theo dõi các hạng mục đã triển khai (Đợt 1A, Đợt 1B, Đợt 2)

| Hạng mục | Trạng thái | File/Module | Cách kiểm chứng | Ghi chú |
|---|---|---|---|---|
| Giữ nguyên chế độ cũ & benchmark SLA (`ULTRA_FAST`, `BALANCED`) | Hoàn tất (`579da20`) | `backend/app/pipeline/vad.py`, `backend/app/pipeline/context.py`, `backend/app/orchestrator/pipeline_orchestrator.py` | `pytest tests/test_pipeline_vad.py tests/test_pipeline_context.py tests/test_pipeline_orchestrator.py` | Không đổi bất kỳ hằng số hay luồng thực thi nào của `ULTRA_FAST` / `BALANCED`; `_idle_config()` giữ tương thích với `test_power_profile.py`. |
| Thêm profile mặc định `STABLE_2_3S` (gom câu, MT context & đệm phát giữ nhịp 2–3s) | Hoàn tất (`579da20`) | `backend/app/core/schemas.py`, `backend/app/pipeline/vad.py`, `backend/app/pipeline/prosody.py`, `backend/app/pipeline/mt_client.py`, `backend/app/audio/playback.py`, `backend/app/orchestrator/pipeline_orchestrator.py`, `web/V2VInterpreter.Contracts/SidecarContracts.cs`, `web/V2VInterpreter.Web/Services/SessionControlController.cs` | `pytest tests/test_core_contracts.py tests/test_pipeline_orchestrator.py tests/test_audio_playback.py` & `dotnet test` | Cô lập hoàn toàn sau `SpeedMode.STABLE_2_3S`: VAD `min_silence=704ms / soft_commit=2.4s / max=4.0s`, coalescer `1.35s / 320 chars`, MT context `3` lượt / `560` chars, FIFO `8.0s` + prebuffer `0.65s`. |
| Tắt mặc định Adaptive TTS Speed (WSOLA 1.0x→1.55x), khóa `1.0x` và thêm mức đọc chậm `0.85x / 0.90x` | Hoàn tất (`579da20`) | `backend/app/audio/playback.py`, `backend/app/pipeline/tts.py`, `backend/app/orchestrator/pipeline_orchestrator.py`, `web/V2VInterpreter.Web/Components/SessionControlPanel.razor` | `pytest tests/test_audio_playback.py tests/test_pipeline_tts.py` & `dotnet test` | Vá cấp phát `time_scale_wsola()` cho `speed < 1.0`; ưu tiên `speed` native của Piper/Kokoro cho `0.85x / 0.90x`; khóa cứng tốc độ khi `adaptiveSpeedEnabled = false`. |
| Bộ từ điển chuyên ngành theo chủ đề (`glossaries/*.json`) & API nạp 1-click giữ tên riêng/sửa tay | Hoàn tất (`efbcc94`) | `glossaries/cybersecurity.json`, `glossaries/economics.json`, `glossaries/education.json`, `backend/app/api/glossary_store.py`, `backend/app/api/runtime.py`, `backend/app/api/routes.py` | `pytest tests/test_core_contracts.py tests/test_sidecar_rest.py` & `dotnet test` | 3 chủ đề mẫu (12 thuật ngữ/chủ đề), hỗ trợ tìm theo ID/tên/từ khóa tiếng Việt không dấu; `POST /api/glossary/topics/load` mặc định `merge=true` để bảo toàn tên riêng đã ghim và mục sửa tay. |
| Web Cockpit: chọn/nhập chủ đề 1-click & bảng **Chú thích thuật ngữ** trực tiếp | Hoàn tất (`efbcc94`) | `web/V2VInterpreter.Web/Components/GlossaryDrawer.razor`, `web/V2VInterpreter.Web/Services/GlossaryDrawerController.cs`, `web/V2VInterpreter.Web/Services/SidecarApiClient.cs`, `web/V2VInterpreter.Web/wwwroot/app.css` | `dotnet test web/V2VInterpreter.sln` (`SubtitleAndGlossaryTests`, `SidecarClientTests`) | Chỉ hiển thị các thuật ngữ **thực sự xuất hiện** trong bản dịch của phiên kèm số lần xuất hiện, cập nhật live theo `LiveSubtitleFeedController`. |
| Xuất biên bản `.MD` tự động đính kèm bảng **Chú thích thuật ngữ** (không vỡ `.TXT` / `.SRT`) | Hoàn tất (`efbcc94`) | `backend/app/api/exporter.py`, `backend/app/api/routes.py` | `pytest tests/test_sidecar_rest.py -k export` | Tự động nối mục `## Chú thích thuật ngữ` cuối `.MD` khi có thuật ngữ khớp (escape ký tự `|`); `.TXT` và `.SRT` giữ nguyên định dạng tuyệt đối. |
| Lọc ồn chủ động CPU (`0 MB` VRAM) cho Micro vật lý trước Silero VAD v5 + công tắc Web Cockpit | Hoàn tất (Đợt 2) | `backend/app/audio/noise_suppression.py`, `backend/app/core/schemas.py`, `backend/app/orchestrator/pipeline_orchestrator.py`, `web/V2VInterpreter.Contracts/SidecarContracts.cs`, `web/V2VInterpreter.Web/Services/SessionControlController.cs`, `web/V2VInterpreter.Web/Components/SessionControlPanel.razor` | `pytest tests/test_audio_capture.py tests/test_core_contracts.py tests/test_pipeline_vad.py` & `dotnet test` | High-pass Butterworth `85 Hz` + Wiener overlap-add 50% (COLA chuẩn) chạy `< 0.5 ms` / khung `32 ms` trên CPU (`0 MB` VRAM); chỉ kích hoạt trên `AudioSourceMode.MICROPHONE`, bỏ qua hoàn toàn WASAPI Loopback & Browser Tab. |
| Hướng dẫn cấu hình phòng họp (1 Micro → xử lý → tai nghe kiểm âm & trình duyệt chiếu TV) | Hoàn tất (Đợt 2) | `USER_GUIDE.md` (Mục 3.3 & 3.4) | Rà soát trực tiếp `USER_GUIDE.md` | Có sơ đồ luồng tín hiệu, quy tắc chống hồi âm (không xuất TTS ra loa TV/phòng) và hướng dẫn kéo tab `http://localhost:5000` sang màn hình TV (`F11`). |
| Lưu giữ chỉnh sửa phụ đề liền mạch / cuộn WIP trước góp ý | Hoàn tất (`c93e6a5`) | `web/V2VInterpreter.Web/Components/LiveSubtitlePanel.razor`, `web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs`, `web/V2VInterpreter.Web/wwwroot/js/transcriptScroll.js` | `dotnet test` (`SubtitleAndGlossaryTests`) | Commit tách riêng để giữ lịch sử rõ ràng trước các đợt sửa theo góp ý. |

---

## 2. Đánh giá khả thi cho Đợt 3 (Tách riêng — chưa triển khai trong nhánh này)

### 2.1. Tách giọng nhiều người nói song song (Speaker Diarization / Multi-Speaker Separation)

| Tiêu chí | Đánh giá chi tiết |
|---|---|
| **Mức độ khả thi** | **Trung bình–Cao** cho *diarization luân phiên* (gắn nhãn `Người nói 1 / 2` giữa các lượt); **Thấp** cho *tách nguồn nói đè đồng thời* (overlapped speech separation) trên laptop RTX 3050 6 GB realtime. |
| **Ràng buộc phần cứng (`<= 4800 MB` VRAM)** | Hệ thống hiện dùng `~2740 MB` VRAM (AC) / `~1920 MB` (pin). Các mô hình tách nguồn chồng lấn (SepFormer, MossFormer2) tiêu tốn thêm `1.0–2.0 GB` VRAM và cần nhân đôi luồng ASR + MT song song, dễ vượt trần `4800 MB` và phá vỡ độ trễ `2–3 s`. Ngược lại, **speaker embedding CPU ONNX** (`sherpa-onnx` WeSpeaker / 3D-Speaker) tốn `0 MB` VRAM, ~`100 MB` RAM và ~`30–80 ms` CPU mỗi lượt. |
| **Tác động UX / Audio** | Trên một tai nghe kiểm âm duy nhất, phát đồng thời 2 giọng TTS cho 2 người nói đè sẽ gây rối tai. Hướng thực tế là gắn nhãn người nói (`[Speaker 1]`, `[Speaker 2]`) trên phụ đề trực tiếp và biên bản `.MD`/`.SRT`. |
| **Đề xuất Đợt 3** | **Pha 3A:** Tích hợp online speaker diarization 100% CPU (`0 MB` VRAM) sau VAD / trước ASR để gắn `speakerId` vào `SidecarEventDto`, hiển thị thẻ màu người nói trên Web Cockpit và xuất thêm cột `Speaker` trong `.MD`. Không chạy tách nguồn nói đè GPU mặc định. |

### 2.2. Mở rộng thêm 4 ngôn ngữ: Nga (`ru`), Pháp (`fr`), Hàn (`ko`), Ý (`it`)

| Chặng pipeline | Nga (`ru`) | Pháp (`fr`) | Ý (`it`) | Hàn (`ko`) | Ghi chú kỹ thuật |
|---|---|---|---|---|---|
| **VAD (Silero v5)** | Sẵn sàng | Sẵn sàng | Sẵn sàng | Sẵn sàng | Độc lập ngôn ngữ, `0` thay đổi. |
| **ASR (`faster-whisper`)** | Sẵn sàng | Sẵn sàng | Sẵn sàng | Sẵn sàng | `large-v3-turbo` & `small` hỗ trợ sẵn cả 4 ngôn ngữ; cần mở rộng `LanguageCode` + kiểm thử lại khiên chống ảo giác. |
| **MT (`HY-MT1.5-1.8B`)** | Khả thi | Khả thi | Khả thi | Khả thi | Cần chạy benchmark chất lượng cặp chéo trực tiếp sang `vi` (ví dụ `ko→vi`, `ru→vi`, `it→vi`), vì mô hình `1.8B` có thể kém ổn định hơn so với cặp có `en`/`zh`. |
| **TTS CPU (`0 MB` VRAM)** | **Cao** (Piper `ru_RU-irina/denis`) | **Cao** (Piper `fr_FR-siwis/upmc`) | **Cao** (Piper `it_IT-paola/riccardo`) | **Trung bình** (Piper chính thức chưa mạnh; cần đánh giá `vits-mms-kor` hoặc `MeloTTS-KR` ONNX CPU) | Mỗi giọng Piper thêm ~`60–80 MB` dung lượng ổ đĩa, `0 MB` VRAM, nạp lười (lazy-load) theo ngôn ngữ đích đang chọn để không tăng RAM khởi động. |
| **Chunker / Prosody / Discourse** | Latin/Cyrillic (tách theo khoảng trắng) | Latin (tách theo khoảng trắng) | Latin (tách theo khoảng trắng) | Hangul (tách theo khoảng trắng nhưng cần tinh chỉnh ngưỡng từ & mẫu câu hỏi) | Cần bổ sung tập câu hỏi, từ đệm (`disfluencies`) và bản đồ rút gọn lời nói cho từng ngôn ngữ mới. |

**Đề xuất lộ trình Đợt 3 cho đa ngôn ngữ:**
1. **Pha 3A (Nhanh, rủi ro thấp):** Bổ sung `fr`, `it`, `ru` dùng bộ giọng Piper VITS CPU chính thức + lazy-load theo ngôn ngữ đích + mở rộng `LanguageCode` đồng bộ Python/C#.
2. **Pha 3B:** Đánh giá chất lượng dịch `ko↔vi` trên `HY-MT1.5-1.8B` và chọn động cơ TTS tiếng Hàn ONNX CPU đạt `RTF < 0.25` trước khi bật chính thức `ko`.
