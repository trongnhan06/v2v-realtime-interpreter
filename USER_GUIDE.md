# HƯỚNG DẪN SỬ DỤNG — Phiên Dịch Tai Nghe Realtime `v1.7`

> Dành cho người dùng cuối (không cần biết lập trình). Phiên bản `v1.7-turbo-diarization-world` (kế thừa `v1.6-studio-flow`, `v1.5-cabin-interpreter`, `v1.4-elastic-edge`, `v1.3-semantic-prosody` và `v1.2-subsecond-complete`), chạy hoàn toàn trên máy của bạn tại `http://localhost:5000`.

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

- Cách nhanh nhất: **nhấp đúp `stop_interpreter.bat`** — tự gọi dừng phiên để **khôi phục âm lượng gốc**, rồi tắt sạch Sidecar, Web Cockpit và `llama-server` (0 tiến trình sót).
- Hoặc quay lại cửa sổ đen và nhấn **`Ctrl + C`** (cách này cũng tự dọn sạch và trả âm lượng về như cũ).
- Nếu bạn lỡ đóng cửa sổ đen bằng nút `X` rồi mở lại `start_interpreter.bat`, launcher sẽ **tự nhận diện phiên cũ thuộc `D:\BTL` và dọn sạch** để khởi động lại (ổn định, không cần Task Manager). Nếu cổng bị một ứng dụng **lạ** chiếm, launcher vẫn từ chối an toàn và báo rõ tên + PID.

> **Lưu ý:** Luôn tắt bằng `stop_interpreter.bat`, `Ctrl + C` hoặc đóng cửa sổ, thay vì tắt máy đột ngột, để âm lượng các ứng dụng họp được trả về như cũ.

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
3. Trong mục **Âm thanh thông minh**, giữ bật **Lọc ồn chủ động cho Micro (CPU)** (0 MB VRAM — lọc tiếng quạt, điều hòa, ù điện 50/60 Hz trước khi qua Silero VAD v5; có thể tắt nếu dùng micro phòng thu đã có DSP riêng).
4. Bấm **Bắt đầu phiên**, rồi nói bình thường.

### 3.4. Cấu hình phòng họp trực tiếp (1 Micro → Tai nghe kiểm âm & Chiếu TV)

Sơ đồ khuyến nghị khi triển khai thuyết trình / hội thảo trực tiếp trong một phòng họp:

```text
  [1 Micro phòng họp / bàn hội nghị]
                 │  (USB / Jack 3.5mm → Bật "Lọc ồn chủ động cho Micro (CPU)")
                 ▼
  [Laptop chạy AI Engine + Web Cockpit (http://localhost:5000)]
         ├──► Đường ÂM THANH (Tai nghe kiểm âm):
         │      • Chọn riêng tai nghe ở ô "Tai nghe đầu ra"
         │      • KHÔNG xuất giọng TTS ra loa phòng họp / loa TV (tránh vòng lặp hồi âm)
         └──► Đường HÌNH ẢNH (TV / Máy chiếu hiển thị script):
                • Nối HDMI/USB-C ở chế độ Extend Display
                • Mở thêm tab/cửa sổ http://localhost:5000 kéo sang màn hình TV, nhấn F11
                • Giữ chế độ "Văn bản liền mạch" + bảng "Chú thích thuật ngữ" để cả phòng theo dõi
```

**Thiết lập gợi ý cho phòng họp:**
- **Chế độ tốc độ:** chọn mặc định **🎯 Ổn định (2–3s)**, tắt **Tự tăng tốc đuổi kịp**, giữ tốc độ đọc cố định `1.00x` (hoặc `0.90x` / `0.85x` nếu người nghe cần nghe chậm, rõ).
- **Từ điển chủ đề:** chọn sẵn bộ chủ đề (ví dụ *An ninh mạng*, *Kinh tế*, *Giáo dục*) trong ngăn **Từ điển chuyên ngành** → bấm **Nạp chủ đề**, và ghim thêm tên diễn giả ở ô **Tên riêng cần giữ nguyên**.
- **Biên bản sau cuộc họp:** bấm **Xuất .MD** để tải biên bản song ngữ tự động kèm bảng **Chú thích thuật ngữ** đã thực sự xuất hiện trong buổi họp.

---

## 4. Điều khiển phiên dịch

### 4.1. Cấu hình phiên

- **Hướng phiên dịch:** chọn **Ngôn ngữ nguồn** (`Tự nhận diện` + 10 ngôn ngữ: Việt, Anh, Trung, Nhật, Hàn, Pháp, Đức, Tây Ban Nha, Ý, Nga) và **Ngôn ngữ đích** (10 ngôn ngữ), hoặc bấm nút **⇄** để đảo chiều nhanh.
- **Tai nghe đầu ra:** mặc định là **"Theo mặc định hệ thống Windows (Tự động chuyển)"** — bạn cắm/rút tai nghe hay chuyển Bluetooth thì bản dịch tự phát ra thiết bị mặc định mới trong **dưới 85 ms** (không cần dừng phiên). Chỉ chọn tay khi muốn ghim cố định một tai nghe.
- **Chế độ tốc độ:**
  - **⚡ Siêu nhanh** — ưu tiên độ trễ thấp, luôn đọc trọn 100% câu (không cắt ngang giữa câu) và tự tăng tốc `1.0x → 1.55x`.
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
5. **Ghim nhanh tên riêng:** gõ danh sách tên người tham dự cách nhau dấu phẩy (hoặc xuống dòng) vào ô **Tên riêng cần giữ nguyên** — ví dụ `Somchai, Nattapong, Pichaya` — rồi bấm **Ghim tên riêng**. Mỗi tên được thêm thành cặp `Tên → Tên` để ASR và MT **giữ nguyên** khi dịch.

### 4.3. Giảm âm tự động (Auto-Ducking)

Khi bật **Tự giảm âm ứng dụng đang họp**, âm lượng của ứng dụng nguồn (Zoom/Teams…) sẽ tự nhỏ lại trong lúc tai nghe phát bản dịch, rồi tự trả về mức cũ. Kéo thanh **Mức giảm âm** để chọn mức nhỏ (ví dụ 25%).

Bản dịch còn tự tăng tốc đuổi kịp trong khoảng **`1.0x → 1.55x`** (giữ nguyên cao độ giọng nói) theo cả tốc độ nói của người nguồn lẫn độ sâu hàng đợi âm thanh — bật/tắt bằng ô **Tự tăng tốc đuổi kịp (1.0x–1.55x)**.

Âm lượng gốc **luôn được khôi phục** khi dừng phiên, kể cả khi ứng dụng gặp lỗi.

### 4.4. Ngắt câu đang đọc (Barge-in)

Đang nghe bản dịch mà người nói tiếp tục? Bấm **Ngắt câu đang đọc** — bản dịch hiện tại dừng ngay để nhường chỗ cho câu mới (không phải chờ đọc hết).

### 4.5. Xuất biên bản

Trong bảng **Phụ đề song ngữ**, câu đang nói/đang dịch luôn được ghim ở **vị trí #1 trên cùng** (chế độ **Mới nhất trên cùng**) — bạn không bao giờ phải cuộn tay xuống dưới. Bấm nút **↓ Mới nhất trên cùng** để đổi sang thứ tự cũ → mới nếu cần; thứ tự xuất biên bản vẫn luôn là xuôi thời gian.

Bấm một trong ba nút để xuất:

| Định dạng | Dùng để |
|---|---|
| `.TXT` | Dán nhanh vào chat, email |
| `.MD` | Lưu ghi chú Markdown có tiêu đề, thời gian |
| `.SRT` | Phụ đề cho video/ghi âm cuộc họp |

Tệp được tải về máy với mã hoá UTF-8 (tiếng Việt và tiếng Trung hiển thị đúng).

### 4.6. Chế độ Thông minh Dùng Pin & KHÔNG cần sạc (`v1.4`)

Hệ thống **tự nhận biết đang cắm sạc hay dùng pin** (qua Win32 `GetSystemPowerStatus`, không cần bạn cấu hình) và tự tối ưu để vẫn dịch mượt **dưới 1 giây** khi họp bằng pin — **bạn không bao giờ bị buộc phải cắm sạc**:

| Trạng thái | Mô hình nhận dạng giọng nói (ASR) | Tối ưu tự động |
|---|---|---|
| **Cắm sạc (AC)** | `faster-whisper-large-v3-turbo` (`int8`) — chất lượng cao nhất | Đầy đủ phụ đề tạm (`partial`) + bản dịch trực tiếp |
| **Dùng pin (30 W)** | `faster-whisper-small` (`int8`, nhẹ hơn ~3.3x, tốn ít pin hơn) | Bỏ qua phụ đề tạm trên GPU để bản dịch cuối **không phải chờ**; tắt Windows EcoQoS để TTS/VAD vẫn chạy trên P-core; giữ máy không ngủ sâu giữa cuộc họp |
| **Không có GPU rời / ép CPU** | `faster-whisper-small` (`int8`) chạy **100% CPU P-core** | `llama-server` chạy `0` lớp GPU (`-ngl 0`) + VAD/TTS CPU → **`0 MB` VRAM**, vẫn dịch được trên laptop văn phòng |

- **Rút sạc giữa cuộc họp vẫn an toàn:** `PowerProfileWatcher` phát hiện trong `<= 2.0 s`, tắt ngay phụ đề tạm và **hoán đổi nóng** ASR sang bản nhẹ giữa hai câu — không mất phiên, không có cú giật `7 giây` như trước. Cắm sạc lại được chống nhiễu `5.0 s` trước khi quay về bản chất lượng cao.
- Muốn ép chế độ (ví dụ để thử nghiệm): đặt biến môi trường `V2V_POWER_PROFILE=battery` (hoặc `ac`) trước khi chạy `start_interpreter.bat`; mặc định `auto` là tự phát hiện.
- Muốn chạy hoàn toàn trên CPU (không dùng GPU): đặt `V2V_DEVICE_PREFERENCE=cpu` trước khi chạy. Hệ thống tự dò P-core Intel và ghim luồng vào đó.
- Bản dịch cuối (`FinalAsr → FinalMt`) và âm thanh đọc ra **luôn đầy đủ 100% câu** ở mọi chế độ — chỉ phụ đề tạm (chữ đang chạy) là được lược bớt khi dùng pin để tiết kiệm GPU và pin.

### 4.7. Văn bản liền mạch & 13 giọng đọc Studio (`v1.6`)

- **Hai chế độ xem phụ đề:** thanh trên cùng của bảng **Phụ đề song ngữ trực tiếp** có nút chuyển **`Văn bản liền mạch`** (mặc định) và **`Dạng thẻ chi tiết`**.
  - **Văn bản liền mạch:** phụ đề chạy liền mạch như đang gõ bàn phím theo từng đoạn văn, có con trỏ nhấp nháy `▍` ở cuối câu đang dịch; chỉ tự xuống đoạn khi người nói nghỉ `>= 6 giây`, khi đổi cặp ngôn ngữ, hoặc khi đoạn đã dài `>= 420 ký tự` và hết câu. Bấm **`Hiện bản gốc`** để bật/tắt đoạn văn bản gốc song song; khi cuộn lên xem lại, nút **`↓ Về cuối văn bản`** đưa bạn về ngay dòng đang dịch. Nút **`.TXT` / `.MD` / `.SRT`** và **`Xóa màn hình`** vẫn hoạt động như cũ.
  - **Dạng thẻ chi tiết:** giữ nguyên từng thẻ phụ đề kèm chỉ số TTFA/ASR/MT/TTS và nút **`↓ Mới nhất trên cùng`** để kiểm tra độ trễ từng lát cắt.
- **Chọn giọng đọc bản dịch:** ngay dưới phần ngôn ngữ / tốc độ có dropdown **`Giọng đọc bản dịch`** — mặc định **`Mặc định siêu nhanh (Piper)`**, hoặc chọn trong **13 giọng CPU `0 MB` VRAM** có sẵn trên đĩa theo ngôn ngữ đích:
  - **Tiếng Việt (7 giọng):** Piper siêu nhanh + 6 giọng VieNeu 24 kHz Studio (*Minh Quân, Xuân Tiên, Ái Hân, Adam, Trúc Ly, Hữu Quân*).
  - **Tiếng Anh (3 giọng):** Piper Lessac + Kokoro *Heart*, *Michael*.
  - **Tiếng Trung (3 giọng):** Piper Huayan + Kokoro *Xiaobei*, *Yunxi*.
  - Đang họp mà đổi giọng, hệ thống tự gửi cấu hình nóng (`PATCH /api/session/config`) — **không cần dừng phiên**, giọng mới có hiệu lực ngay ở mệnh đề tiếp theo.
- **Nói ngắn gọn, dịch sát nghĩa:** bản dịch tự nén các cụm hành chính dài thành từ nói ngắn gọn (ví dụ *"một cách tức thời" → "ngay"*, *"in order to" → "to"*) mà vẫn giữ nguyên 100% nghĩa, số liệu và tên riêng; đồng thời không còn chèn thừa `"và "` khi nối mệnh đề và không lặp lại câu cũ trên các mảnh nói ngắn.

### 4.8. 10 ngôn ngữ thế giới & phân biệt người nói CPU (`v1.7`)

- **10 ngôn ngữ — 90 cặp dịch:** Tiếng Việt, Anh, Trung, Nhật, Hàn, Pháp, Đức, Tây Ban Nha, Ý, Nga (chọn trong **Ngôn ngữ nguồn** / **Ngôn ngữ đích**; nguồn có thêm **Tự nhận diện**). **Giọng đọc bản dịch** tự lọc theo ngôn ngữ đích trong tổng **26 giọng CPU `0 MB` VRAM** (Piper + VieNeu + Kokoro/Mimic3), nạp lười theo ngôn ngữ đang dùng. Nếu thiếu gói giọng của ngôn ngữ mới, chạy `scripts\setup_world_models.ps1` (tải sẵn model 10 ngôn ngữ + bộ phân biệt giọng CPU); thiếu giọng đọc thì hệ thống vẫn hiển thị phụ đề bản dịch bình thường.
- **Phân biệt người nói (CPU `0 MB` VRAM):** trong mục **Âm thanh thông minh**, chọn **Phân biệt người nói**:
  - `Tắt (1 người nói · tối ưu tốc độ)` — mặc định, giống hệt phiên bản cũ.
  - `Phân biệt người nói (CPU 0 MB VRAM)` — gắn thẻ màu **Người nói 1 / 2 / ...** trên phụ đề, chạy song song với nhận dạng giọng nói nên gần như không tăng độ trễ.
  - `Tách & ưu tiên giọng chính khi nói đè (CPU)` — khi hai người nói chồng tiếng, hệ thống tách ưu tiên giọng chính trước khi nhận dạng để bản dịch không bị lẫn tiếng.
- **Thẻ người nói & nói song song:** phụ đề hiển thị **thẻ màu người nói** cạnh thời gian (bấm vào thẻ để ghim ưu tiên), và nhãn màu vàng **`Nói song song`** khi phát hiện hai người nói đè nhau. Ở **Văn bản liền mạch**, đổi người nói sẽ **tự xuống đoạn mới** để dễ theo dõi; dòng **`Đang ưu tiên: spk-…`** xuất hiện trong bảng điều khiển kèm nút **`Bỏ ghim`**.
- **Ghim 1 chạm "Ưu tiên giọng này":** bấm thẻ người nói (trong **Văn bản liền mạch** hoặc **Dạng thẻ chi tiết**) để ghim giọng đó — hệ thống tự chuyển sang chế độ ưu tiên giọng chính khi nói đè (`PATCH /api/session/config` nóng, không cần dừng phiên). Bấm lại thẻ đang ghim hoặc nút **Bỏ ghim** để nhả.
- **Biên bản theo người nói:** khi phiên có dữ liệu phân biệt giọng, file `.TXT` / `.MD` / `.SRT` tự thêm tên người nói (và nhãn `Nói song song` nếu có nói đè); phiên không bật phân biệt giọng giữ định dạng cũ y hệt.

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
7. Quan sát thanh thông số: **VRAM** (khoảng 2.7 GB), **TTFA p50** (khoảng 590 ms), **Độ trễ loa** (TTFA + phần âm thanh còn xếp hàng), **llama-server: Sẵn sàng**.

**Phút 1:40 — Từ điển & giảm âm**
8. Mở **Từ điển chuyên ngành**, nhập `AI agent => tác nhân AI`, bấm **Thêm & Áp dụng** — câu tiếp theo sẽ dùng đúng thuật ngữ.
9. Bật **Tự giảm âm**, kéo mức giảm về 25% — âm thanh video nhỏ lại mỗi khi bản dịch đang đọc.

**Phút 2:20 — Ngắt lời & đảo chiều**
10. Bấm **Ngắt câu đang đọc** để thử barge-in.
11. Bấm **⇄** đảo chiều sang Việt → Anh, nói một câu tiếng Việt bằng micro (chọn nguồn **Micro**).

**Phút 2:50 — Kết thúc**
12. Bấm **Dừng phiên** → xuất biên bản **.SRT**.
13. Nhấn `Ctrl + C` ở cửa sổ đen (hoặc nhấp đúp `stop_interpreter.bat`) để tắt sạch.

---

## 6. Xử lý sự cố thường gặp

| # | Hiện tượng | Nguyên nhân & cách xử lý |
|---|---|---|
| 1 | Cửa sổ báo cổng `8001/5000/8081` bị chiếm bởi **ứng dụng lạ** (kèm tên + PID) | Launcher chỉ tự dọn tiến trình **thuộc `D:\BTL`**; nếu là ứng dụng khác, hãy tắt ứng dụng đó (hoặc chạy `stop_interpreter.bat` để chắc chắn ứng dụng của Phiên Dịch đã tắt) rồi chạy lại. |
| 2 | Báo `Thieu mo hinh ASR/MT/TTS` | Thư mục `D:\BTL\models` bị xoá hoặc sao chép thiếu. Khôi phục lại thư mục `models` (4 bộ mô hình) rồi chạy lại. |
| 3 | Trình duyệt mở lên báo `Không kết nối được` | Web Cockpit chưa kịp khởi động hoặc đã dừng. Xem cửa sổ đen: nếu có dòng `[X]`, mở `D:\BTL\logs\web.err.log` để xem chi tiết; thường do cổng 5000 bận. |
| 4 | Không nghe thấy bản dịch | (a) Tai nghe chưa chọn đúng ở **Tai nghe đầu ra**; (b) với Tab trình duyệt, chưa tích **"Chia sẻ âm thanh của tab"**; (c) ứng dụng nguồn đang tắt tiếng (mute). |
| 5 | Chọn tab xong nhưng phụ đề trống | Video đang im lặng/đệm nhạc quá nhỏ. Hệ thống có "khiên chống ảo giác" nên bỏ qua khoảng lặng — hãy phát đoạn có lời nói rõ. |
| 6 | Máy chậm, VRAM gần 4.8 GB | Đóng bớt ứng dụng nặng (game, trình duyệt nhiều tab, Photoshop). Nếu vẫn cao, dùng chế độ **🎯 Cân bằng** ít tốn tài nguyên hơn. |

**Xem log khi cần báo lỗi:** mọi log nằm trong `D:\BTL\logs\` (`sidecar.out.log`, `sidecar.err.log`, `web.out.log`, `web.err.log`, `build.log`). Gửi kèm các tệp này khi cần hỗ trợ.

---

## 7. Hiệu năng thực đo trên RTX 3050 6GB

**Mới trong `v1.7-turbo-diarization-world` (`ADR-012`):**

- **10 ngôn ngữ / 90 cặp dịch / 26 giọng CPU:** đo thật trên pin (`gpu_battery`, `P13-T02`): Processing TTFA **p50 443.91 ms / p95 871.24 ms**, Perceived **p50 459.81 ms / p95 1058.91 ms**, Peak VRAM **2028.5 MB**, `12/12` gates PASS.
- **Phân biệt người nói & tách giọng CPU (`0.00 MB` VRAM delta):** `pyannote-segmentation-3-0` phát hiện nói đè **0.9867** (đơn giọng `0.0`) trong **43.04 ms** (ấm); `3D-Speaker` phân biệt 2 giọng thật **8/8 = 100%** (đặt lại số thứ tự mỗi phiên mới); STFT Wiener `focusDominant` nâng tương quan giọng đích **`0.8205 → 0.8741`** và giảm giọng đè **`0.7379 → 0.5160`**, không vỡ tiếng (peak `0.5225`). Chọn `Tắt` để giữ nguyên hành vi 1 giọng như cũ.

**Lịch sử `v1.6-studio-flow` (`ADR-011`):**

- **Phụ đề văn bản liền mạch + 13 giọng Studio CPU:** mặc định `Văn bản liền mạch` kiểu gõ bàn phím (tự xuống đoạn khi nghỉ `>= 6 s` / đổi chiều / đủ `420` ký tự hết câu, con trỏ `▍`), toggle `Dạng thẻ chi tiết`, `Hiện bản gốc`, chọn nóng giữa 13 giọng đọc (`7 VI + 3 EN + 3 ZH`) với **`0 MB` VRAM** thêm; giọng VieNeu 24 kHz và Kokoro-82M chạy 100% CPU.
- **Cabin precision & nói ngắn gọn:** bỏ hẳn chèn thừa `"và "`, không lặp câu cũ trên mảnh ngắn (`<= 5` từ / `<= 16` chữ Hán), không biến câu gián tiếp `"how salt performs"` hay vế nối tiếp `"is still a mystery"` thành câu hỏi `?`, và nén từ vựng phát âm VI/EN/ZH ngắn hơn `>= 15%` mà giữ nguyên nghĩa.
- **Đo thật trên pin (`gpu_battery`, `V2V_POWER_PROFILE=battery`):** Processing TTFA **p50 474.24 ms / p95 990.24 ms**, Perceived **p50 534.46 / p95 1408.74 ms**, Fast EN `1.25x` **511.32 / 1293.07 ms**, Peak VRAM **1918.05 MB**, **12/12 gates PASS**, `0` ảo giác, `0` zombie.

**Lịch sử `v1.5-cabin-interpreter` (`ADR-010`):**

- **Dịch như phiên dịch cabin:** câu dài bị cắt thành nhiều lát vẫn được nối mạch tự nhiên — bỏ từ đệm/nói lắp (`"um, uh, we we need..."` → `"we need..."`), nối keo liên kết khi mệnh đề trước còn mở (`"và trên cơ sở đó,"`), dự phóng cặp cấu trúc (`Not only … but also`, `Although … however`, `If … then`) và bẻ lái mượt (`however`, `actually`, `"is a complete myth"`) **không bao giờ nói "xin lỗi"**.
- **Treo giọng an toàn thanh điệu:** mệnh đề còn dang dở chỉ nghỉ `75 ms` (sàn `50 ms`) với ngữ điệu lên nhẹ thay vì hạ giọng dứt khoát; câu trọn nghĩa vẫn nghỉ `260 ms`/`320 ms`. Tiếng Việt và tiếng Trung **không bị đổi cao độ** nên thanh điệu giữ nguyên 100%.
- **Chạy pin mượt hơn:** TTS CPU tự tắt Windows EcoQoS khi nạp giọng, giữ luồng ONNX trên P-core nên mỗi mệnh đề vẫn ~`75 ms` khi đang dùng pin 30 W.

**Đã có từ `v1.4-elastic-edge` (`ADR-009`):**

- **Không cần sạc, không cần GPU rời:** hệ thống tự chọn 3 tầng `gpu_ac` / `gpu_battery` / `cpu_edge`. Trên laptop không có GPU rời (hoặc khi đặt `V2V_DEVICE_PREFERENCE=cpu`), toàn bộ AI chạy trên CPU P-core với **`0 MB` VRAM**.
- **Rút sạc giữa cuộc họp không còn giật:** phát hiện trong `<= 2.0 s`, hoán đổi nóng ASR `large-v3-turbo → small:int8` giữa hai câu (giải phóng ~800 MB VRAM, không mất phiên); cắm lại được chống nhiễu `5.0 s`.
- **Tiết kiệm pin hơn:** `llama-server` bật `-fa on -ctk q8_0 -ctv q8_0 --threads <P-core>`, giảm ~47% bộ nhớ KV cache và điện năng GPU.

**Đã có từ `v1.3-semantic-prosody` (`ADR-008`):**

- **Không còn dịch nhầm câu hỏi:** nếu người nói bị ngắt giữa câu hỏi (`"...không?"`, `"...chưa?"`, `"...đúng không?"`, `"...吗?"`, `"...right?"`) hoặc lên giọng cuối câu, hệ thống giữ lại tối đa `750 ms` để ghép với mảnh nói tiếp **trước khi dịch**, nên câu hỏi luôn ra đúng dạng nghi vấn (không bị dịch thành khẳng định/phủ định). Câu đã trọn nghĩa vẫn được xử lý ngay lập tức (`0 ms` chờ).
- **Ngắt nghỉ rõ ràng giữa các câu:** sau khi cắt khoảng lặng thừa của giọng đọc, hệ thống chủ động chèn khoảng nghỉ chuẩn ngữ điệu — `120 ms` giữa các mệnh đề, `260 ms` khi hết câu, `320 ms` khi hết câu hỏi (co lại tối thiểu `80 / 180 / 220 ms` khi đọc nhanh) — để hai câu khác nhau không còn bị đọc dính liền.

| Chỉ số | Giá trị đo thật | Giới hạn |
|---|---|---|
| Peak VRAM toàn hệ thống | **2740 MB** | ≤ 4800 MB |
| TTFA (Siêu nhanh, 6 chiều VI↔EN↔ZH) | **p50 592 ms** / p95 675 ms | < 850 / < 1000 ms |
| TTFA khi soak mật độ cao | **p50 583 ms** / p95 611 ms | < 850 / < 1000 ms |
| Độ trễ cảm nhận liên tục (`P7-T01`) | **p50 589.1 ms** / p95 1401.4 ms | — |
| Đọc trọn câu (`v1.2`, `ADR-006`) | **0% cắt ngang giữa câu** (Iron Law) | 0 continuation drops |
| Tốc độ đọc thích ứng (`v1.2`) | **1.0x → 1.55x** theo WPM + hàng đợi | Cao độ giữ nguyên |
| **Chế độ pin 30 W (`ADR-007`)** | **Processing p50 574.0 ms / p95 643.8 ms**, Perceived p50 593.4 ms / p95 1316.9 ms, VRAM **1938 MB** | p50 < 600 / p95 < 1000 ms |
| **Bảo toàn câu hỏi (`v1.3`, `ADR-008`)** | **6/6 câu hỏi thật** giữ đúng dạng nghi vấn (`EN→VI`, `VI→EN`, `EN→ZH`) | 6/6 |
| **Ngắt nghỉ ngữ điệu (`v1.3`)** | **120 / 260 / 320 ms** sau mệnh đề / câu / câu hỏi | ≥ 80 / 180 / 220 ms |
| **Hot-swap nguồn điện (`v1.4`, `ADR-009`)** | **`<= 2.0 s`** phát hiện + ASR swap giữa câu | Không rớt phiên |
| **KV cache Q8_0 (`v1.4`)** | `-fa on -ctk q8_0 -ctv q8_0` | ~47% KV RAM |
| **CPU-Edge không GPU (`v1.4`)** | `faster-whisper-small:int8` + `llama-server -ngl 0` | **0 MB VRAM** |
| **Bẻ lái & keo liên kết (`v1.5`, `ADR-010`)** | **`0` câu xin lỗi**, keo nối tự nhiên (`và trên cơ sở đó,` / `mà còn` / `tuy nhiên, thực tế thì`) | 0 apology |
| **Treo giọng (`v1.5`, `ADR-010`)** | **`75 ms`** (sàn `50 ms`) + fade `4 ms` khi mệnh đề mở; câu trọn nghĩa `260/320 ms` | Thanh điệu VI/ZH nguyên vẹn |
| Báo cáo kiểm chứng `v1.5` | `benchmarks/continuous_realtime_report.json` + `tests/test_cabin_discourse.py` | Chạy `benchmarks/verify_continuous_realtime.py` |
| Tự chuyển loa khi đổi thiết bị Windows (`P7-T02`) | **72.75–85.27 ms** | < 85 ms (mục tiêu) |
| Ảo giác trên clip im lặng/tạp âm | **0** | 0 |
| Fault-injection sống (kill/restart, churn, khôi phục âm lượng) | **5/5 PASS** | 5/5 |
| **10 ngôn ngữ / 26 giọng CPU (`v1.7`, `ADR-012`)** | **Pin: TTFA p50 443.91 ms / p95 871.24 ms**, Perceived `459.81 / 1058.91 ms`, VRAM **2028.5 MB** | `< 850 / < 1000 ms` |
| **Tách giọng đa người nói CPU (`v1.7`)** | **`0.00 MB` VRAM delta**, `pyannote` ấm **43.04 ms**, phân biệt giọng **8/8 (100%)**, nói đè **0.9867** | `0 MB` VRAM |

> Con số thực tế dao động ±10% tùy ứng dụng đang mở và độ dài câu nói.

---

*Phiên bản tài liệu: `v1.7-turbo-diarization-world` (nền `v1.6-studio-flow` + `v1.5-cabin-interpreter` + `v1.4-elastic-edge` + `v1.3-semantic-prosody` + `v1.2-subsecond-complete`) — cập nhật 2026-12-30. Xem thêm [README.md](README.md) để biết kiến trúc kỹ thuật.*
