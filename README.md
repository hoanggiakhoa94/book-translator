# Book Translator

Ứng dụng dịch truyện Trung -> Việt bằng Gemini, hỗ trợ dịch từ web/file, lưu tiến độ theo chương và xuất EPUB.

## 1) Tính năng nổi bật
- Dịch truyện từ URL hoặc file/folder `.txt`.
- Chọn model Gemini trực tiếp trên giao diện.
- Hỗ trợ model Gemini mới: có thể gõ tay model bất kỳ trong ô chọn model.
- Tự động retry với model chất lượng cao khi cần.
- Hỗ trợ nhiều prompt style, giữ ngữ cảnh dịch bằng placeholder:
  - `{source_text}`
  - `{glossary}`
  - `{previous_context}`
  - `{sentences_list}`
- Xuất EPUB và theo dõi tiến độ/lịch sử dịch.

## 2) Yêu cầu
- Python 3.10+
- `pip`
- Gemini API key (tạo tại Google AI Studio)

## 3) Cài đặt nhanh
```bash
git clone https://github.com/hoanggiakhoa94/book-translator.git
cd book-translator

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 4) Cấu hình API key
Ứng dụng đọc key theo thứ tự:
1. Biến môi trường `GEMINI_API_KEY`
2. Key đã lưu trong Settings của app

Ví dụ:
```bash
export GEMINI_API_KEY="your_key_here"
```

## 5) Chạy ứng dụng
### GUI
```bash
./.venv/bin/python __main__.py
```

### CLI (tuỳ chọn)
```bash
./.venv/bin/python cli.py \
  --book_url "<url>" \
  --model-name "gemini-2.5-flash" \
  --prompt_style 1 \
  --output_directory "<thu_muc_output>"
```

## 6) Dùng model Gemini mới hơn
- Trong màn hình dịch, ô model là `editable`.
- Bạn có thể nhập trực tiếp model mới (ví dụ dòng `gemini-2.5-*`) mà không cần sửa code.
- Nếu model retry không khả dụng, hệ thống sẽ fallback về model chính để không dừng job.

## 7) Hướng dẫn Git/GitHub dễ hiểu
### Quy trình chuẩn mỗi lần làm việc
```bash
git pull
git checkout -b feature/ten-tinh-nang
# code...
git add .
git commit -m "feat: mo ta thay doi"
git push -u origin feature/ten-tinh-nang
```

### Đẩy thẳng lên nhánh chính (khi làm repo cá nhân)
```bash
git add .
git commit -m "chore: update project"
git push origin main
```

### Trước khi push, luôn kiểm tra nhanh bảo mật
```bash
rg -n "AIza|GEMINI_API_KEY|API_KEY|SECRET|token"
```
Nếu thấy key thật, xoá ngay khỏi code rồi mới commit.

## 8) `.gitignore` đã chặn file thừa
Đã bỏ qua sẵn:
- `.venv/`, `venv/`
- `__pycache__/`, `*.pyc`
- `.env`, `.env.*`
- `.DS_Store`
- cache/build/log phổ biến

## 9) Cấu trúc thư mục chính
- `gui/`: giao diện PyQt5
- `translator/`: logic dịch, prompt, model manager
- `config/`: cấu hình model/prompt/settings
- `downloader/`: tải nội dung từ nguồn web
- `epub/`: xuất EPUB

## 10) Troubleshooting nhanh
- Thiếu thư viện: chạy lại `pip install -r requirements.txt` trong `.venv`.
- Lỗi API key: kiểm tra `GEMINI_API_KEY` hoặc nhập lại trong Settings.
- Cảnh báo font trên macOS: thường không chặn app chạy.

## 11) Dịch sách PDF kỹ thuật (Anh -> Việt) bằng model local (Ollama)
Không cần API key. Yêu cầu: đã cài [Ollama](https://ollama.com) và model, vd `ollama pull gemma3:12b`.

```bash
# Chia PDF thành file nhỏ theo chương (hoặc --pages-per-file 20)
python pdf_cli.py split "book.pdf" -o books/split

# Dịch thử 10 trang
python pdf_cli.py run "book.pdf" -o books/test --pages 23-32

# Dịch cả cuốn (dừng bằng Ctrl+C, chạy lại lệnh sẽ dịch tiếp phần còn thiếu)
python pdf_cli.py run "book.pdf" -o books/book

# Dịch lại các đoạn bị lỗi / chỉ xuất lại file
python pdf_cli.py translate -o books/book --retry-failed
python pdf_cli.py build -o books/book --bilingual
```

Cách hoạt động (`pdf_translator/`):
- Tách PDF theo chương (bookmark), nhận diện tiêu đề, đoạn văn, danh sách, khối code (font monospace), ảnh.
- **Khối code và ảnh không gửi cho model**, giữ nguyên 100%.
- Inline code `...` và URL được thay bằng `[[c1]]`; keyword trong `glossary.txt` được đánh dấu `[[array]]` để model chép nguyên; bản dịch thiếu/sai dấu sẽ bị dịch lại.
- Gửi theo nhóm tối đa 12 đoạn / 2000 ký tự, lưu tiến độ sau mỗi nhóm (`translated/ch_XXX.json`).
- Chặn lỗi lệch đoạn: placeholder đánh số duy nhất trong nhóm, kiểm tra số thứ tự danh sách, độ dài, bản dịch trùng nhau.
- Đầu ra: `book_vi.md`, `book_vi.html`, `book_vi.epub`.
- Sửa `glossary.txt` trong thư mục đầu ra để đổi thuật ngữ giữ nguyên / cách dịch; dòng `sai => đúng` là quy tắc sửa sau khi dịch.

### Kiểm tra chất lượng sau khi dịch
Cần thêm `ollama pull bge-m3` (chấm điểm) và một model mạnh hơn để review, vd `ollama pull gemma3:27b`.

```bash
# 1. Thống nhất thuật ngữ theo glossary.txt (lệnh run đã tự chạy bước này)
python pdf_cli.py polish -o books/book
# 2. Chấm điểm nghĩa câu gốc ↔ bản dịch bằng embedding, đánh dấu 5% đoạn thấp nhất
python pdf_cli.py score -o books/book --percent 5
# 3. Model mạnh hơn kiểm tra và sửa các đoạn đã đánh dấu (xem quality/review_changes.json)
python pdf_cli.py review -o books/book --model gemma3:27b
python pdf_cli.py build -o books/book
```
Đoạn đã review được đánh dấu `reviewed` và không bị review lại; bản trước khi sửa lưu ở `vi_before_review`.

### Thống nhất thuật ngữ và đo chất lượng
```bash
# Mỗi thuật ngữ tiếng Anh đã được dịch thành những cách nào (-> quality/terms_report.md).
# Chọn một cách cho mỗi từ rồi ghi vào glossary.txt ("sai => đúng"), chạy lại polish.
python pdf_cli.py terms -o books/book

# Đo một cấu hình dịch trên bộ chuẩn có bản tham chiếu đã duyệt (quality/bench_refs.json)
python pdf_cli.py bench -o books/book --model gemma3:12b --name thu-nghiem --context 2
```
- `--context 2` (mặc định): gửi kèm 2 đoạn đã dịch ngay trước làm ngữ cảnh. Trên bộ chuẩn: chrF +1,1 và nhanh hơn ~25%.
- `--style`: thêm hướng dẫn văn phong vào prompt. Với gemma3:12b gần như không có tác dụng nên mặc định tắt.
- So sánh model trên bộ chuẩn (chấm mù 20 đoạn): gemma3:12b 79,5 · gemma3:27b 73,5 · qwen3:14b 73/100; 27b chậm gấp 20 lần.
