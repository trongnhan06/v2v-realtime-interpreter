# HƯỚNG DẪN SỬ DỤNG — Phiên Dịch Tai Nghe Realtime `v1.0`

> Dành cho người dùng cuối (không cần biết lập trình). Phiên bản `v1.0-production`, chạy hoàn toàn trên máy của bạn tại `http://localhost:5000`.

---

## 1. Chuẩn bị trước khi họp

| Hạng mục | Yêu cầu |
|---|---|
| Hệ điều hành | Windows 11 (Build 26200 trở lên) |
| Card đồ họa | NVIDIA GeForce RTX 3050 6GB (hoặc mạnh hơn) |
| CPU / RAM | Intel Core i7-13620H (16 luồng) / 16 GB RAM |
| Tai nghe | Tai nghe có dây hoặc không dây (bắt buộc — chống vọng âm) |
| Dung lượng trống | Khoảng 15 GB cho 4 mô hình AI (đã cài sẵn) |

**Trước khi bắt đầu:**

1. Cắm tai nghe và kiểm tra máy đã nhận tai nghe (âm thanh phát ra tai nghe, không phát ra loa).
2. Đóng các ứng dụng không cần thiết để GPU có đủ bộ nhớ (VRAM).
3. Kiểm tra bạn đang ở thư mục cài đặt `D:\BTL` (chứa `start_interpreter.bat`).
4. Không cần mở bất kỳ cửa sổ dòng lệnh nào — mọi thứ chạy bằng **1 cú nhấp đúp**.

> **Mẹo:** Nếu họp bằng Zoom / Microsoft Teams / Google Meet, hãy mở ứng dụng đó **trước**, rồi mới khởi động Phiên Dịch để danh sách "Ứng dụng đang phát" hiện đúng tên.

---

## 2. Khởi động & Tắt an toàn (1-Click)

### Khởi động

1. Mở thư mục `D:\BTL`.
2. **Nhấp đúp** vào `start_interpreter.bat`.
3. Cửa sổ đen hiện lên và tự động:
   - Kiểm tra môi trường (Python, 4 mô hình AI, .NET 8.0, 3 cổng mạng).
   - Khởi động **AI Engine** (`127.0.0.1:8001`) và chờ đủ 4 bộ máy: VAD, ASR (nhận dạng giọng nói), MT (dịch), TTS (đọc tiếng).
   - Khởi động **Web Cockpit** (`http://localhost:5000`) và tự mở trình duyệt.
4. Khi cửa sổ hiện dòng `HE THONG DANG CHAY - SAN SANG PHIEN DICH`, bạn đã sẵn sàng.

Lần chạy đầu tiên có thể mất **40–90 giây** (nạp mô hình AI). Các lần sau nhanh hơn nhờ bộ nhớ đệm.

### Tắt

- Quay lại cửa sổ đen và nhấn **`Ctrl + C`**, hoặc chỉ cần **đóng cửa sổ**.
- Hệ thống sẽ tự động: dừng phiên đang chạy → **khôi phục âm lượng gốc** của ứng dụng họp → tắt sạch mọi tiến trình (không để "tiến trình ma" chiếm GPU).

> **Lưu ý:** Luôn tắt bằng `Ctrl + C` (hoặc đóng cửa sổ) thay vì tắt máy đột ngột, để âm lượng các ứng dụng họp được trả về như cũ.

---

## 3. Ba chế độ thu âm (chọn trong mục "Nguồn âm thanh")

### 3.1. Ứng dụng Windows (WASAPI Loopback) — khuyên dùng cho Zoom / Teams / Zalo

1. Mở ứng dụng họp và cho phát âm thanh (ví dụ: vào phòng họp).
2. Trong Cockpit, chọn **Ứng dụng Windows**.
3. Ở ô **Ứng dụng đang phát**, chọn ứng dụng có nhãn `[Đang phát]` (ví dụ `[Đang phát] Zoom`).
4. Bấm **Bắt đầu phiên**.

Hệ thống thu trực tiếp âm thanh của riêng ứng dụng đó — không lẫn tiếng thông báo, không lẫn micro của bạn.

### 3.2. Tab trình duyệt — cho Google Meet / YouTube / hội thảo online

1. Chọn **Tab trình duyệt**.
2. Bấm **Bắt đầu phiên** → trình duyệt hỏi chọn nguồn chia sẻ.
3. Chọn tab đang họp và **tích vào ô "Chia sẻ âm thanh của tab"** (rất quan trọng — nếu không tích sẽ không có tiếng).
4. Bấm **Chia sẻ**.

Khi bạn bấm "Stop sharing" trên thanh trình duyệt, Cockpit sẽ tự dừng phiên.

### 3.3. Micro vật lý — cho họp trực tiếp / thuyết trình tại phòng

1. Chọn **Micro**.
2. Ở ô **Thiết bị thu âm**, chọn micro của bạn (tai nghe hoặc micro rời).
3. Bấm **Bắt đầu phiên**, rồi nói bình thường.

---

## 4. Điều khiển phiên dịch

### 4.1. Cấu hình phiên

- **Hướng phiên dịch:** chọn **Ngôn ngữ nguồn** (`Tự nhận diện` / Tiếng Việt / Tiếng Anh / Tiếng Trung) và **Ngôn ngữ đích**, hoặc bấm nút **⇄** để đảo chiều nhanh.
- **Tai nghe đầu ra:** chọn đúng tai nghe để nghe bản dịch (mặc định được đánh dấu "mặc định").
- **Chế độ tốc độ:**
  - **⚡ Siêu nhanh** — ưu tiên độ trễ thấp (< 1 giây), câu được cắt theo cụm ngắn.
  - **🎯 Cân bằng** — câu dài hơn, mượt hơn, trễ cao hơn một chút.
- **Áp dụng cài đặt:** đổi cấu hình **ngay khi đang chạy** mà không cần dừng phiên.

### 4.2. Từ điển chuyên ngành sống

1. Mở ngăn **Từ điển chuyên ngành** (bấm **Mở rộng**).
2. Thêm từng thuật ngữ: nhập **Thuật ngữ nguồn** → **Bản dịch chuẩn** → chọn ngôn ngữ → **Thêm & Áp dụng**.
3. Hoặc dùng **Nhập nhanh nhiều dòng**: mỗi dòng một thuật ngữ theo dạng
   ```text
   Kubernetes = Kubernetes
   SLO => Cam kết mức dịch vụ
   pipeline = quy trình xử lý
   ```
   Dòng trống và dòng bắt đầu bằng `#` bị bỏ qua. Bấm **Nhập hàng loạt**.
4. Từ điển được áp dụng **ngay lập tức** cho cả nhận dạng giọng nói và bản dịch — rất hữu ích với tên riêng, tên sản phẩm, thuật ngữ kỹ thuật.

### 4.3. Giảm âm tự động (Auto-Ducking)

Khi bật **Tự giảm âm ứng dụng đang họp**, âm lượng của ứng dụng nguồn (Zoom/Teams…) sẽ tự nhỏ lại trong lúc tai nghe phát bản dịch, rồi tự trả về mức cũ. Kéo thanh **Mức giảm âm** để chọn mức nhỏ (ví dụ 25%).

Âm lượng gốc **luôn được khôi phục** khi dừng phiên, kể cả khi ứng dụng gặp lỗi.

### 4.4. Ngắt câu đang đọc (Barge-in)

Đang nghe bản dịch mà người nói tiếp tục? Bấm **Ngắt câu đang đọc** — bản dịch hiện tại dừng ngay để nhường chỗ cho câu mới (không phải chờ đọc hết).

### 4.5. Xuất biên bản

Trong bảng **Phụ đề song ngữ**, bấm một trong ba nút:

| Định dạng | Dùng để |
|---|---|
| `.TXT` | Dán nhanh vào chat, email |
| `.MD` | Lưu ghi chú Markdown có tiêu đề, thời gian |
| `.SRT` | Phụ đề cho video/ghi âm cuộc họp |

Tệp được tải về máy với mã hoá UTF-8 (tiếng Việt và tiếng Trung hiển thị đúng).

---

## 5. Kịch bản Demo 3 phút

> Dùng để thử nghiệm hoặc trình diễn cho đồng nghiệp.

**Phút 0:00 — Chuẩn bị**
1. Cắm tai nghe. Mở sẵn một video tiếng Anh ngắn trên YouTube (hoặc mở Zoom test).
2. Nhấp đúp `start_interpreter.bat`, chờ dòng `HE THONG DANG CHAY`.

**Phút 0:30 — Bắt đầu**
3. Trong Cockpit: chọn **Tab trình duyệt** (hoặc **Ứng dụng Windows** nếu dùng Zoom).
4. Đặt **Ngôn ngữ nguồn = Tiếng Anh**, **Ngôn ngữ đích = Tiếng Việt**, chế độ **⚡ Siêu nhanh**.
5. Bấm **Bắt đầu phiên** và chọn tab video, **tích "Chia sẻ âm thanh của tab"**.

**Phút 1:00 — Trải nghiệm**
6. Phát video. Sau khoảng 1 giây, bạn nghe bản dịch tiếng Việt trong tai nghe và thấy phụ đề song ngữ chạy theo.
7. Quan sát thanh thông số: **VRAM** (khoảng 2.7 GB), **TTFA p50** (khoảng 590 ms), **llama-server: Sẵn sàng**.

**Phút 1:40 — Từ điển & giảm âm**
8. Mở **Từ điển chuyên ngành**, nhập `AI agent => tác nhân AI`, bấm **Thêm & Áp dụng** — câu tiếp theo sẽ dùng đúng thuật ngữ.
9. Bật **Tự giảm âm**, kéo mức giảm về 25% — âm thanh video nhỏ lại mỗi khi bản dịch đang đọc.

**Phút 2:20 — Ngắt lời & đảo chiều**
10. Bấm **Ngắt câu đang đọc** để thử barge-in.
11. Bấm **⇄** đảo chiều sang Việt → Anh, nói một câu tiếng Việt bằng micro (chọn nguồn **Micro**).

**Phút 2:50 — Kết thúc**
12. Bấm **Dừng phiên** → xuất biên bản **.SRT**.
13. Nhấn `Ctrl + C` ở cửa sổ đen để tắt sạch.

---

## 6. Xử lý sự cố thường gặp

| # | Hiện tượng | Nguyên nhân & cách xử lý |
|---|---|---|
| 1 | Cửa sổ báo `Cong 8001/5000 dang bi chiem` | Một lần chạy trước chưa tắt hết. Mở Task Manager → tắt các tiến trình `python.exe`, `dotnet.exe`, `llama-server.exe` còn sót → chạy lại. |
| 2 | Báo `Thieu mo hinh ASR/MT/TTS` | Thư mục `D:\BTL\models` bị xoá hoặc sao chép thiếu. Khôi phục lại thư mục `models` (4 bộ mô hình) rồi chạy lại. |
| 3 | Trình duyệt mở lên báo `Không kết nối được` | Web Cockpit chưa kịp khởi động hoặc đã dừng. Xem cửa sổ đen: nếu có dòng `[X]`, mở `D:\BTL\logs\web.err.log` để xem chi tiết; thường do cổng 5000 bận. |
| 4 | Không nghe thấy bản dịch | (a) Tai nghe chưa chọn đúng ở **Tai nghe đầu ra**; (b) với Tab trình duyệt, chưa tích **"Chia sẻ âm thanh của tab"**; (c) ứng dụng nguồn đang tắt tiếng (mute). |
| 5 | Chọn tab xong nhưng phụ đề trống | Video đang im lặng/đệm nhạc quá nhỏ. Hệ thống có "khiên chống ảo giác" nên bỏ qua khoảng lặng — hãy phát đoạn có lời nói rõ. |
| 6 | Máy chậm, VRAM gần 4.8 GB | Đóng bớt ứng dụng nặng (game, trình duyệt nhiều tab, Photoshop). Nếu vẫn cao, dùng chế độ **🎯 Cân bằng** ít tốn tài nguyên hơn. |

**Xem log khi cần báo lỗi:** mọi log nằm trong `D:\BTL\logs\` (`sidecar.out.log`, `sidecar.err.log`, `web.out.log`, `web.err.log`, `build.log`). Gửi kèm các tệp này khi cần hỗ trợ.

---

## 7. Hiệu năng thực đo trên RTX 3050 6GB

| Chỉ số | Giá trị đo thật (`P6-T01` / `P6-T02`) | Giới hạn |
|---|---|---|
| Peak VRAM toàn hệ thống | **2740 MB** | ≤ 4800 MB |
| TTFA (Siêu nhanh, 6 chiều VI↔EN↔ZH) | **p50 592 ms** / p95 675 ms | < 850 / < 1000 ms |
| TTFA khi soak mật độ cao | **p50 583 ms** / p95 611 ms | < 850 / < 1000 ms |
| Ảo giác trên clip im lặng/tạp âm | **0** | 0 |
| Fault-injection sống (kill/restart, churn, khôi phục âm lượng) | **5/5 PASS** | 5/5 |

> Con số thực tế dao động ±10% tùy ứng dụng đang mở và độ dài câu nói.

---

*Phiên bản tài liệu: `v1.0-production` — cập nhật 2026-12-13. Xem thêm [README.md](README.md) để biết kiến trúc kỹ thuật.*
