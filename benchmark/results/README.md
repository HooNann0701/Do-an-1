# Kết quả phân tích

Các file trong thư mục này do `benchmark/analyze.py` tạo ra từ dữ liệu trong `benchmark/data/`, không sửa tay. Tạo lại:

```bash
cd benchmark
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python analyze.py
```

Trên Linux và macOS, thay `.venv/Scripts/python` bằng `.venv/bin/python`.

Khi thư mục `.venv` nằm trong repo, `./mvnw validate` ở máy cá nhân báo lỗi vì luật nohttp quét cả mã nguồn của thư viện Python. Pipeline không bị
ảnh hưởng do chạy trên bản checkout không có `.venv`; ở máy cá nhân thì xóa `.venv` trước khi chạy Maven.

Xem bằng dashboard (chỉ mở trên máy đang chạy):

```bash
.venv/Scripts/python -m streamlit run dashboard.py
```

## Cách tính

- **Dữ liệu được tính:** lần chạy thành công, bỏ lần chạy bỏ đi (`discard`) và lần warm-up. Mỗi cấu hình có đúng 20 lần; thiếu hoặc thừa thì
  script dừng. Không loại lần chạy nào vì chậm bất thường.
- **Đại lượng chính:** `total_seconds`, từ lúc nền tảng tạo pipeline tới lúc bước cuối xong. Báo kèm `pipeline_formula_seconds`, tức
  T_build + T_test + T_package + T_deploy.
- **Kiểm định:** Kruskal-Wallis cho ba nền tảng, Mann-Whitney U hai phía cho từng cặp. `p_holm` là p-value đã hiệu chỉnh Holm trong từng nhóm so
  sánh, tính riêng cho mỗi đại lượng: 4 cấu hình (Kruskal-Wallis), 12 cặp nền tảng, 6 cặp cache, 6 cặp kiểu chạy. `significant` là `true` khi
  `p_holm` nhỏ hơn 0,05.
- **Cỡ hiệu ứng:** Cliff's delta, từ −1 tới 1; bằng 1 khi mọi lần chạy ở nhóm đầu đều lâu hơn mọi lần chạy ở nhóm sau. Mức độ theo trị tuyệt
  đối: dưới 0,147 không đáng kể, dưới 0,33 nhỏ, dưới 0,474 trung bình, còn lại lớn. Kruskal-Wallis dùng epsilon bình phương.
- **Khoảng tin cậy 95%** của chênh lệch trung vị: bootstrap 10 000 lần, seed cố định nên chạy lại ra cùng kết quả.
- **p95** nội suy tuyến tính. Với 20 lần chạy, p95 nằm giữa hai giá trị lớn nhất nên nhạy với điểm ngoại lai.

## Bảng

| File | Nội dung |
|---|---|
| `summary.csv` | Thống kê mô tả của 12 cấu hình: tổng thời gian, T_pipeline theo công thức, thời gian chờ |
| `stages.csv` | Thống kê mô tả của từng bước |
| `platform_tests.csv` | Kruskal-Wallis giữa ba nền tảng |
| `platform_pairs.csv` | So sánh từng cặp nền tảng |
| `cache_effect.csv` | So sánh không cache và có cache |
| `parallel_effect.csv` | So sánh tuần tự và song song |
| `sensitivity.csv` | Ba bảng so sánh trên được tính lại theo cách chọn dữ liệu khác, để xem kết luận có đổi không |
| `pace_checks.csv` | So các lần chạy trước và sau khi đổi nhịp chạy |
| `overhead.csv` | Thời gian chờ, khởi tạo môi trường, lấy mã nguồn, khôi phục và lưu cache, cộng cả pipeline |
| `breakdown.csv` | Tổng thời gian ở kiểu tuần tự, chia thành phần điều phối của nền tảng và phần việc |
| `timeline.csv` | Lúc bắt đầu, lúc kết thúc của từng bước tính từ khi tạo pipeline và thời lượng của bước, trung vị |
| `resources.csv` | CPU, RAM khi rảnh và khi chạy; số phút máy mỗi lần chạy |
| `failures.csv` | Danh sách lần chạy hỏng |

Các cột dùng chung ở bảng so sánh:

| Cột | Ý nghĩa |
|---|---|
| `metric` | Đại lượng đem so sánh |
| `first`, `second` | Hai nhóm; với cache là `no_cache` và `cache`, với kiểu chạy là `sequential` và `parallel` |
| `difference_seconds` | Trung vị nhóm đầu trừ trung vị nhóm sau; số dương nghĩa là nhóm sau nhanh hơn |
| `difference_percent` | Chênh lệch trên tính theo phần trăm của nhóm đầu |
| `difference_ci_low_seconds`, `difference_ci_high_seconds` | Hai đầu của khoảng tin cậy 95% |
| `u_statistic`, `h_statistic` | Trị số của kiểm định |
| `p_value`, `p_holm`, `significant` | p-value trước và sau hiệu chỉnh, có ý nghĩa thống kê hay không |
| `cliffs_delta`, `effect_magnitude`, `epsilon_squared` | Cỡ hiệu ứng |

`sensitivity.csv` chỉ liệt kê những so sánh có số liệu thay đổi. Cột kết thúc bằng `_main` là kết quả chính, `_check` là kết quả tính lại.
`same_conclusion` là `true` khi hai cách cho chênh lệch cùng chiều và cùng có (hoặc cùng không có) ý nghĩa thống kê. Cột này không nói gì về độ
lớn; độ lớn thay đổi bao nhiêu xem ở `difference_change_seconds`.

| Giá trị `check` | Cách tính lại |
|---|---|
| `without_cache_miss` | Bỏ các lần có cache nhưng vẫn phải tải vài tệp của Maven |
| `without_cleaning_time` | Trừ thời gian xóa cache khỏi tổng thời gian của biến thể không cache |
| `without_missed_overlap` | Bỏ hai lần song song của GitHub mà `unit-test` phải chờ khoảng 67 giây nên hai bước không chạy cùng lúc |
| `fast_pace_only` | Tuần tự không cache: chỉ giữ các lần chạy sát nhau, cùng nhịp với các lần có cache |
| `slow_pace_only` | Tuần tự không cache của GitHub và GitLab: chỉ giữ 5 lần chạy cách nhau 55 phút, cùng kiểu giãn nhịp với các lần song song không cache |

### Chia tổng thời gian thành từng phần

`breakdown.csv` chia mỗi lần chạy tuần tự thành các phần không chồng nhau, cộng lại đúng bằng `total_seconds`. Trung vị của từng phần cộng lại có thể
lệch vài giây so với trung vị của tổng.

| Giá trị `component` | Ý nghĩa |
|---|---|
| `waiting_seconds` | Không có bước nào đang chạy |
| `job_edge_seconds` | Mở và đóng job: phần của bước nằm ngoài mọi thao tác mà nền tảng ghi lại; GitLab gồm cả lúc mở và dừng container chạy script |
| `preparation_seconds` | Khởi tạo môi trường và lấy mã nguồn |
| `cache_seconds` | Khôi phục và lưu cache Maven |
| `artifact_seconds` | Chuyển artifact giữa các bước |
| `orchestration_seconds` | Tổng năm phần trên: phần điều phối |
| `maven_seconds` | Bốn lệnh Maven, theo thời gian Maven tự báo |
| `docker_seconds` | `docker-image` và `deploy`, trừ các phần điều phối: xóa cache Docker, đăng nhập, build, push, pull, chờ ứng dụng sẵn sàng |
| `other_seconds` | Còn lại trong bốn bước Maven, chủ yếu là khởi động Maven Wrapper, tải bản Maven khi không có cache, dọn thư mục |
| `work_seconds` | Tổng ba phần trên: phần việc |

Ranh giới giữa các phần không hoàn toàn giống nhau ở ba nền tảng, nhưng sai khác nhỏ và không đổi thứ hạng của phần điều phối:

- Jenkins: lúc mở job (khoảng 1 giây mỗi lần chạy) nằm trong `waiting_seconds`; các khe hở giữa hai thao tác nằm trong `job_edge_seconds`. Thao tác tính
  khóa cache (khoảng 1,3 giây mỗi lần chạy có cache) nằm trong `other_seconds`.
- GitHub: các step "Set up JDK 21" và "Post ..." (khoảng 2 tới 3 giây mỗi lần chạy) nằm trong `other_seconds` và `docker_seconds`.

Bảng này đọc `benchmark/data/log_times.csv`. Tạo lại file đó từ dữ liệu gốc (thư mục `benchmark/data/raw/`, không đưa lên repo vì chứa log đầy đủ):

```bash
.venv/Scripts/python analyze.py --extract-logs
```

### Hạn chế khi diễn giải

- **Lợi ích song song ở Jenkins không cache** (4,8 giây): cả 20 lần tuần tự chạy sát nhau, cả 20 lần song song chạy cách nhau 55 phút, nên không
  tách được phần do chạy song song và phần do đổi nhịp. Cặp có cache của Jenkins chạy xen kẽ và không cho thấy khác biệt.
- **Lợi ích song song ở GitLab không cache:** 9,0 giây (2,7%) khi tính mọi lần, 24,0 giây (6,8%) khi chỉ tính các lần cùng nhịp chậm.
- **GitHub so với GitLab, tuần tự không cache:** chênh 26,8 giây (7,3%) khi tính mọi lần, 11,4 giây (3,1%) khi chỉ tính 5 lần nhịp chậm của mỗi
  bên. Mức 3,1% nhỏ hơn độ lệch lớn nhất giữa ba máy ảo (4,1% ở phép biên dịch).
- **Lợi ích của cache ở kiểu song song:** các lần không cache chạy giãn nhịp, các lần có cache chạy sát nhau. Không có dữ liệu cùng nhịp để kiểm tra
  lại; ở kiểu tuần tự thì có, và kết quả gần như không đổi.
- **Độ lệch chuẩn của GitHub** cao hơn hẳn ở ba cấu hình (14 tới 21 giây) vì mỗi cấu hình có một lần chạy mà một hoặc hai bước phải chờ khoảng 67 giây
  mới được giao cho runner. Các lần này vẫn được giữ trong kết quả chính.

### Tài nguyên

Trong `resources.csv`, `state` là `idle` (mẫu cách mọi lần chạy ít nhất 60 giây) hoặc `running`. Khi chạy, mỗi lần chạy cho một giá trị trung bình
(`_mean`) và một giá trị đỉnh (`_peak`), bảng ghi trung vị của 20 lần. Khi rảnh, bảng ghi trung bình và đỉnh của tất cả các mẫu, `n` là số mẫu.
Các mẫu khi rảnh đều nằm trong khoảng 03:20 tới 03:50 ngày 24/12/2026 (giờ Việt Nam), giữa các lần chạy hỏng vì Maven Central chặn: khoảng 23 phút ở
GitHub, 4 phút ở GitLab, 25 phút ở Jenkins.
Ở biến thể không cache, container staging bị xóa giữa chừng nên số liệu của nó chỉ tính lúc nó đang chạy. `machine_minutes` là tổng thời gian các
bước, tức số phút runner bị chiếm.

## Hình

| File trong `figures/` | Nội dung | Lưu ý khi đọc |
|---|---|---|
| `total_time.png` | Tổng thời gian của 12 cấu hình | Mỗi điểm là một lần chạy; hộp là khoảng tứ phân vị; số ghi dưới mỗi nhóm là trung vị; trục dọc bắt đầu từ 150 giây |
| `step_time.png` | Thời gian từng bước ở kiểu tuần tự | Trung vị |
| `cache_savings.png` | Số giây tiết kiệm được nhờ cache ở từng bước | Kiểu tuần tự |
| `timeline.png` | Trình tự các bước ở kiểu tuần tự và song song | Biến thể có cache; vị trí là trung vị của lúc bắt đầu và lúc kết thúc |
| `overhead.png` | Thời gian chờ và chuẩn bị | Kiểu tuần tự; dấu gạch ngang nghĩa là nền tảng không có hoặc không tách được phần đó |
| `resources.png` | CPU và RAM của máy ảo | Biến thể tuần tự, không cache |
| `run_order.png` | Tổng thời gian theo thứ tự chạy | Dùng để kiểm tra số liệu có trôi theo thời gian hay không. Vùng xám là lúc Maven Central chặn, tới 05:32 là lần đầu gọi thử thành công; biến thể có cache vẫn chạy được trong lúc này |
