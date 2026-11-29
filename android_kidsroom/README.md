# Kidsroom Android — Ứng dụng Học tập & Gia sư AI trên Android

Dự án này (`android_kidsroom`) là phiên bản dành cho hệ điều hành **Android** (điện thoại và máy tính bảng) của phần mềm **Kidsroom**, được sao chép đầy đủ 100% tính năng và cơ sở dữ liệu từ bản Windows.

---

## 1. Các tính năng đã được tích hợp đầy đủ

1. **Làm đề bài (Trắc nghiệm, Trả lời ngắn, Tự luận):**
   - Tích hợp sẵn bộ đề Toán lớp 6 Kết nối tri thức (Đề Học kì I & Giữa học kì I).
   - Tự động chuẩn hóa công thức số mũ (`2^2` ↔ `2²`, `3^(x+1)` ↔ `3ˣ⁺¹`).
   - Giới hạn tối đa 2 lượt nộp mỗi đề trong 1 vòng; đạt từ 50% trở lên được thưởng ngay thời gian sử dụng máy; câu tự luận chuyển vào mục **Duyệt bài** của cha mẹ.
   - Khi làm đủ các đề đang hiển thị sẽ tự động xoay sang vòng mới.
2. **Học bài với Gia sư AI (Gemini API - `gemini-3.5-flash-lite`):**
   - Tích hợp sẵn 4 bài học Toán lớp 6 (40 câu hỏi + lời giải chi tiết).
   - Học sinh chọn bài học cha mẹ cho phép hiển thị:
     - **Trả lời đúng:** Cộng `+1` câu vào tiến độ. Đạt đủ số câu mục tiêu (mặc định 10 câu) sẽ nhận thưởng ngay!
     - **Trả lời sai:** AI giải thích từng bước cách giải, **không tính điểm câu đó** và tự động đưa ra câu hỏi tương tự để học sinh làm lại.
   - **Khóa bài đã hoàn thành & Xoay vòng:** Hoàn thành xong Bài 1 sẽ khóa Bài 1 trong vòng hiện tại, buộc học sinh chọn Bài 2, Bài 3... Khi hoàn thành hết các bài đang hiển thị sẽ tự động mở vòng mới từ đầu.
   - **Chế độ câu hỏi Ngẫu nhiên / Theo thứ tự:** Cha mẹ có thể chọn cho từng bài học ra câu hỏi theo đúng thứ tự (câu 1 -> câu 2...) hoặc xáo trộn ngẫu nhiên mỗi lần mở bài.
   - **Tối ưu chi phí Gemini API:** Tạo sẵn lô 15 câu hỏi chỉ với 1 lần gọi API và lưu vào SQLite; chấm điểm cục bộ miễn phí trước.
3. **Luyện gõ phím tích hợp ngay trên Android:**
   - Phù hợp cho cả bàn phím ảo cảm ứng lẫn bàn phím rời gắn qua Bluetooth/OTG trên máy tính bảng Android.
4. **Quản lý thời gian thưởng & Ghim màn hình Android (Screen Pinning / LockTask):**
   - Sử dụng Android `Activity.startLockTask()` và chặn phím Back khi đang trong giờ học.
   - Khi học sinh bấm **"Sử dụng thiết bị"**, ứng dụng mở khóa `stopLockTask()` và chuyển ra màn hình chính Android để học sinh dùng máy; khi hết giờ hoặc bấm **"Tạm dừng giờ thưởng"**, thời gian còn lại được bảo lưu để cộng dồn vào lần thưởng tiếp theo.
5. **Giao diện Quản lý của Cha mẹ (Bảo vệ bằng mật khẩu PBKDF2-HMAC-SHA256):**
   - Thiết lập tổng số lượt thưởng mỗi ngày, số phút mỗi lần thưởng, thu hồi thời gian thưởng.
   - Nhập/thay đổi Gemini API Key, chọn Model (`gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-3.5-pro`), đặt số câu đúng cần đạt, tạo trước lô 15 câu hỏi bằng AI, bật/tắt hiển thị bài học, đổi thứ tự câu hỏi Ngẫu nhiên / Theo thứ tự.
   - Quản lý kho đề bài, dán JSON để thêm đề mới, duyệt bài tự luận của con.
   - Nút **"Thoát hẳn ứng dụng"** thoát ngay lập tức không cần hỏi lại vì đã nằm trong vùng mật khẩu của cha mẹ.

---

## 2. Cách chạy thử nghiệm và đóng gói file cài đặt `.apk` cho Android

### Cách 1: Đóng gói tự động file `.apk` trên GitHub Actions (Khuyên dùng trên Windows)
Vì công cụ `Buildozer` / `python-for-android` biên dịch NDK trên môi trường Linux, dự án đã cấu hình sẵn workflow tự động tại [`.github/workflows/build-android-apk.yml`](../.github/workflows/build-android-apk.yml):
1. Đẩy (push) code lên GitHub của bạn.
2. Vào tab **Actions** trên GitHub → chọn workflow **"Build Kidsroom Android APK"** → bấm **Run workflow**.
3. Sau khi chạy xong, tải file **`Kidsroom-Android-APK`** (`.apk`) trong mục **Artifacts** về điện thoại/máy tính bảng Android để cài đặt.

### Cách 2: Đóng gói `.apk` trên máy bằng WSL2 (Ubuntu) hoặc Linux
```bash
cd android_kidsroom
sudo apt update && sudo apt install -y git zip unzip openjdk-17-jdk python3-pip autoconf libtool pkg-config zlib1g-dev libncurses5-dev libncursesw5-dev libtinfo5 cmake libffi-dev libssl-dev
pip3 install --user buildozer cython
buildozer android debug
```
File `.apk` sau khi build sẽ nằm tại `android_kidsroom/bin/kidsroom-0.1.0-arm64-v8a_armeabi-v7a-debug.apk`.

### Cách 3: Chạy kiểm thử giao diện ngay trên máy tính
```bash
cd android_kidsroom
pip install kivy
python main.py
```
