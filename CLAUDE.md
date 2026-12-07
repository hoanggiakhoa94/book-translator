# CLAUDE.md

Hướng dẫn cho Claude khi làm việc trong repo này. Trả lời người dùng bằng tiếng Việt.

## Tổng quan

Repo có hai luồng dịch độc lập:

| Luồng | Mục đích | Entry point | Model |
|---|---|---|---|
| Truyện Trung -> Việt | Tải truyện từ web/file `.txt`, dịch theo chương, xuất EPUB | `__main__.py` (GUI PyQt5), `cli.py` | Gemini (cần `GEMINI_API_KEY`) |
| Sách PDF kỹ thuật Anh -> Việt | Tách PDF, trích xuất khối, dịch, xuất MD/HTML/EPUB | `pdf_cli.py` | Ollama local (`gemma3:12b`) |

Hai luồng không dùng chung code. Sửa `pdf_translator/` không ảnh hưởng `translator/` và ngược lại.

## Môi trường

- Windows, dùng `venv\Scripts\python.exe` (venv này đã có PyMuPDF). Repo còn thư mục `.venv/` (theo README cũ); chưa rõ còn dùng không.
- Ollama chạy ở `http://localhost:11434`, GPU RTX 3080 Ti 12GB. Kiểm tra: `ollama ps` phải báo `100% GPU`.
- Console Windows hiển thị `’ “ ” –` thành `�`: đó là lỗi hiển thị, dữ liệu vẫn đúng. Kiểm tra bằng cách đọc file UTF-8, đừng sửa code vì chuyện này.
- `books/` bị gitignore: chứa đầu ra dịch, không commit.

## Pipeline PDF (`pdf_translator/`)

`split` -> `extract` -> `translate` -> `build`, hoặc `run` để làm cả bốn bước.

- `extractor.py`: chia khối `heading / para / bullet / numbered / code / image` theo font, cỡ chữ, vị trí. Header/footer lọc theo tâm dòng trong 8% lề trên/dưới.
- `translator.py`: bảo vệ inline code/URL bằng `[[cN]]`, keyword bằng `[[term]]`; kiểm tra kết quả rồi thử lại theo chunk -> từng đoạn -> chế độ nới lỏng. Khối code và ảnh **không bao giờ** gửi cho model.
- `renderer.py`: chỉ dùng bản dịch khi `src` khớp với văn bản khối hiện tại.
- Glossary nằm ở `<output>/glossary.txt`, tự sinh từ `DEFAULT_GLOSSARY` nếu chưa có. Sửa `DEFAULT_GLOSSARY` thì phải xoá `glossary.txt` của sách cũ để sinh lại.
- Tiến độ lưu theo chunk trong `translated/ch_XXX.json`; chạy lại sẽ tiếp tục, không dịch lại phần đã xong.

### Quy tắc khi sửa pipeline PDF

- Giữ nguyên code, inline code, tên API và keyword trong glossary; chỉ dịch nội dung.
- Sau khi sửa extractor hoặc translator, chạy thử trên trang 23-32 của sách mẫu (Chương 1-2 cuốn *Data Structures & Algorithms in Swift*) và kiểm tra:
  - 0 đoạn `failed`;
  - khối code trong `book_vi.md` giống hệt PDF;
  - không còn `[[`, `@@` trong đầu ra.
  ```powershell
  venv\Scripts\python.exe pdf_cli.py run "<pdf>" -o books\dsa_swift_test --pages 23-32 --title "DSA Swift test"
  ```
- Model 12B hay **lệch đoạn** (viết nội dung đoạn bên cạnh dưới marker `@@N@@`) khi chunk có nhiều đoạn ngắn. Các chốt chặn: placeholder `[[cN]]` đánh số duy nhất trong cả chunk, kiểm tra số thứ tự danh sách, độ dài tối thiểu, và hai đoạn khác nguồn mà ra cùng bản dịch. Không bỏ các chốt này, không tăng chunk quá 12 đoạn / 2000 ký tự.
- Quy tắc `polish` không được đụng vào inline code, URL, tên file (`nodes.swift`) hay từ nối bằng `-`/`/` (`swift-algorithm-club`): đã từng làm hỏng URL.
- Không thêm keyword chung chung (set, graph, element) vào danh sách giữ nguyên: model sẽ dịch thiếu nhất quán. Từ nên dịch cố định thì đưa vào phần ánh xạ `term = bản dịch`.

## Việc cần làm

Ưu tiên từ trên xuống. Đánh dấu `[x]` khi xong.

### Ưu tiên cao
- [x] Commit nhánh `feature/pdf-ollama-translator` (`pdf_cli.py`, `pdf_translator/`, `README.md`, `requirements.txt`).
- [x] Dịch cả cuốn *Data Structures & Algorithms in Swift* (24 phút, `books/dsa_swift/`).
- [x] Hậu kiểm: `polish` / `score` / `review` trong `pdf_translator/quality.py`.
- [ ] Điểm embedding (bge-m3) báo nhầm nhiều ở thuật ngữ chuyên ngành (ma trận kề, cây khung): cân nhắc chuẩn hoá theo độ dài hoặc so sánh dịch ngược.
- [ ] Viết test tự động cho `pdf_translator` (chưa có thư mục `tests/`):
  - `protect`/`restore`: inline code, URL, keyword, số nhiều (`arrays`), keyword nằm trong code;
  - `validate`: thiếu placeholder, thiếu `**bold**`, chưa dịch, rò marker `@@`;
  - `extractor`: so khớp số khối code và heading trên trang mẫu.
- [ ] Xem bản HTML/EPUB trên trình duyệt hoặc trình đọc EPUB thật: bảng, ảnh, code dài, danh sách lồng nhau.

### Chất lượng dịch
- [ ] Truyền ngữ cảnh đoạn trước (`previous_context`) vào prompt để giữ mạch văn giữa các chunk.
- [ ] Bước "rà soát" tuỳ chọn: lần gọi thứ hai sửa câu vụng (ví dụ "value membership" bị dịch thành "quyền sở hữu giá trị").
- [ ] Cho phép chọn model khác (`qwen2.5:14b`, `gemma3:27b` nếu đủ VRAM) và so sánh chất lượng trên cùng trang mẫu.
- [ ] Glossary riêng cho từng sách, có thể mở rộng sau khi đọc thử (ghi lại thuật ngữ đã duyệt).

### Trích xuất PDF
- [ ] Nhận diện bảng (extractor chưa có loại khối `table`; chưa kiểm tra bảng sẽ ra sao).
- [ ] Danh sách lồng nhiều cấp, callout/note box, chú thích ảnh.
- [ ] Giữ comment trong code nguyên văn (hiện không dịch). Cân nhắc tuỳ chọn dịch comment `//` riêng.
- [ ] Thử với sách PDF khác (O'Reilly, Manning) để kiểm tra ngưỡng font/lề không bị khớp riêng cho một cuốn.

### Tích hợp
- [ ] Thêm mục "Dịch PDF" vào GUI PyQt5 (`gui/main_window.py`), chạy trong `QThread`, hiện tiến độ theo chunk.
- [ ] Gom cấu hình Ollama (host, model, `num_ctx`) vào `config/settings.py` thay vì chỉ có tham số CLI.
- [ ] Hợp nhất hai venv (`venv/` và `.venv/`) và cập nhật README cho Windows (`venv\Scripts\python.exe` thay vì `./.venv/bin/python`).

### Dọn dẹp chung
- [ ] `cli.py`: help text của `--start_chapter`/`--end_chapter` đang chép nhầm "URL of the book's main page".
- [ ] `cli.py` dùng `from downloader.factory import *`: đổi thành import tường minh.
