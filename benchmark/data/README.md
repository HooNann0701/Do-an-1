# Bộ dữ liệu thực nghiệm

Dữ liệu đo ba quy trình CI/CD tương đương trên GitHub Actions, GitLab CI và Jenkins, cùng chạy commit mà tag `experiment-v1` trỏ tới.
`<platform>` là `github`, `gitlab` hoặc `jenkins`.

| File | Nội dung | Một dòng là |
|---|---|---|
| `runs_<platform>.csv` | Thời gian và trạng thái của từng lần chạy | một lần chạy pipeline |
| `jobs_<platform>.csv` | Thời gian chi tiết của từng bước | một bước trong một lần chạy |
| `resources_<platform>.csv` | CPU, RAM của máy và các nhóm container | một lần lấy mẫu, cách nhau 2 giây |
| `log_times.csv` | Thời gian lệnh Maven và chuyển artifact, trích từ dữ liệu gốc của các lần chạy tuần tự | một bước trong một lần chạy |
| `vm_equivalence.csv`, `lscpu_vm_*.txt` | Phép đo chứng minh ba máy ảo tương đương | một phép đo |

Quy ước chung:

- Mọi mốc thời gian theo UTC, định dạng ISO 8601. Mọi khoảng thời gian tính bằng giây.
- Ô trống nghĩa là nền tảng không có hoặc không trả về số liệu đó, không phải bằng 0.
- Mốc thời gian lấy từ API của nền tảng. GitHub chỉ trả tới giây, nên mỗi khoảng thời gian của GitHub có thể lệch tới 1 giây; GitLab và
  Jenkins trả tới mili giây.
- File chỉ được ghi thêm, không sửa tay. Lần chạy hỏng vẫn được giữ lại. Riêng `log_times.csv` do `analyze.py --extract-logs` tạo lại từ thư mục
  `raw/`.

## Quá trình thu thập

Chạy từ 01:24 ngày 24/12/2026 tới 06:43 ngày 25/12/2026 (giờ Việt Nam). Mỗi nền tảng có 85 lần chạy thành công: 1 lần bỏ đi và 4 cấu hình,
mỗi cấu hình 1 lần warm-up và 20 lần tính vào kết quả.

| | GitHub Actions | GitLab CI | Jenkins |
|---|---|---|---|
| Số dòng trong `runs_<platform>.csv` | 90 | 88 | 89 |
| Lần chạy hỏng, đã chạy lại | 5 | 3 | 4 |

Trong 12 lần chạy hỏng, 10 lần do Maven Central tạm chặn ba máy vì tải quá nhiều (03:14 tới 03:50 ngày 24/12), 1 lần do máy chủ GitLab lỗi,
1 lần do một test của ứng dụng đỏ ngẫu nhiên.

Những điểm cần xét khi phân tích:

- **Thứ tự:** giai đoạn `1` tới lúc bị chặn, rồi `2b`, rồi phần còn lại của `1` (GitHub và GitLab, `run_index` 17 tới 21), cuối cùng là `2a`.
  Jenkins đã bắt đầu `2a` ngay trước lúc bị chặn nhưng cả 4 lần đều hỏng, nên các lần thành công của `2a` đều nằm ở cuối.
- **Nhịp chạy:** trước khi bị chặn và trong giai đoạn `2b`, lần chạy sau bắt đầu ngay sau lần trước khoảng 15 giây. Từ 09:32 ngày 24/12, các lần chạy
  không cache bắt đầu cách nhau 55 phút. Từ 00:20 ngày 25/12, GitHub (`2a` từ `run_index` 13) và GitLab (`2a` từ `run_index` 12) rút còn khoảng
  41 phút.
- **`vm_equivalence.csv`** giữ mọi lần đo, kể cả những lần chưa đạt; lần áp dụng cho thực nghiệm là `run_id` mới nhất.
- **`cache_miss`:** 10 lần chạy của GitHub và 1 lần của GitLab ở giai đoạn `2b` phải tải lại vài tệp danh mục của Maven. Nên báo kết quả cả khi có
  và khi không có các lần này.

## `runs_<platform>.csv`

| Cột | Ý nghĩa |
|---|---|
| `platform` | Nền tảng |
| `experiment_tag` | Tag Git được chạy |
| `phase` | `discard`: lần chạy bỏ đi sau khi bật máy; `1`: tuần tự, không cache; `2a`: song song, không cache; `2b`: hai biến thể có cache, chạy xen kẽ |
| `cache` | `true` hoặc `false`: có dùng cache Maven và cache Docker hay không |
| `mode` | `sequential`: `static-analysis` chạy sau `unit-test`; `parallel`: hai bước chạy cùng lúc |
| `run_index` | Thứ tự lần chạy trong một cấu hình, bắt đầu từ 1 |
| `attempt` | Lần thử thứ mấy của cùng `run_index`; lớn hơn 1 khi lần trước không thành công |
| `is_warmup` | `true` với lần chạy đầu của mỗi cấu hình; phải loại khi phân tích |
| `run_id` | Mã lần chạy trên nền tảng (run id, pipeline id, số build) |
| `commit_sha` | Commit mà nền tảng thực sự chạy |
| `status` | `success`, `failed`, `cancelled` hoặc `timeout` (quá 45 phút nên bị hủy) |
| `failed_step` | Bước đầu tiên không thành công |
| `created_at` | Lúc nền tảng tạo pipeline, là mốc bắt đầu đo. Jenkins: lúc build vào hàng đợi |
| `started_at` | Lúc bước đầu tiên bắt đầu chạy trên runner |
| `finished_at` | Lúc bước cuối cùng kết thúc |
| `total_seconds` | `finished_at` − `created_at` |
| `queue_seconds` | `started_at` − `created_at`: thời gian chờ trước bước đầu tiên |
| `waiting_seconds` | Phần của `total_seconds` không có bước nào đang chạy, gồm cả `queue_seconds` |
| `pipeline_formula_seconds` | T_build + T_test + T_package + T_deploy, tức tổng thời gian 6 bước; lớn hơn thời gian thực ở chế độ `parallel` |
| `build_seconds` | T_build |
| `unit_test_seconds` | Bước `unit-test`, thuộc T_test |
| `static_analysis_seconds` | Bước `static-analysis`, thuộc T_test |
| `package_seconds` | Bước `package`, thuộc T_package |
| `docker_image_seconds` | Bước `docker-image`, thuộc T_package |
| `deploy_seconds` | T_deploy |
| `platform_reported_seconds` | Tổng thời gian do nền tảng tự báo, chỉ để đối chiếu vì định nghĩa khác nhau: GitHub gồm cả thời gian chờ, GitLab không gồm, Jenkins là thời lượng build |
| `clean_docker_seconds` | Thời gian xóa image và cache Docker ở biến thể không cache; đã nằm trong thời gian bước |
| `clean_maven_seconds` | Thời gian xóa thư mục Maven, chỉ Jenkins cần; đã nằm trong thời gian bước |
| `maven_downloads` | Số file Maven phải tải trong cả lần chạy. Không cache: 4078; dùng lại cache: 0 |
| `validation` | `ok`, hoặc lý do cần xem lại (bảng dưới) |

| Giá trị `validation` | Nghĩa |
|---|---|
| `not_successful` | Lần chạy không thành công |
| `unexpected_download_count` | Biến thể không cache tải khác 4078 file |
| `cache_miss` | Biến thể có cache vẫn phải tải file, không tính lần warm-up |
| `missing_step`, `missing_log` | Thiếu bước hoặc thiếu log |
| `sha_mismatch`, `variant_mismatch` | Sai commit hoặc sai biến thể; script dừng ngay khi gặp |

## `jobs_<platform>.csv`

Các cột `platform`, `run_id`, `phase`, `cache`, `mode`, `run_index`, `attempt`, `is_warmup` giống `runs_<platform>.csv`; ghép hai file bằng
`platform` và `run_id`.

| Cột | Ý nghĩa |
|---|---|
| `step` | Tên bước |
| `status` | Trạng thái của bước |
| `runner_name` | Runner đã chạy bước này, nếu nền tảng có trả về |
| `ready_at` | Lúc mọi bước phải chờ đã xong; với `build` là `created_at` |
| `started_at` | Lúc bước bắt đầu chạy trên runner. Jenkins: thao tác đầu tiên sau khi được cấp executor |
| `finished_at` | Lúc bước kết thúc |
| `wait_seconds` | `started_at` − `ready_at`, định nghĩa giống nhau ở ba nền tảng |
| `platform_queue_seconds` | Thời gian chờ do nền tảng tự ghi nhận, chỉ để đối chiếu; thường ngắn hơn `wait_seconds` |
| `duration_seconds` | `finished_at` − `started_at` |
| `setup_seconds` | Khởi tạo môi trường chạy: bước "Set up job" của GitHub, chuẩn bị container của GitLab; Jenkins không có |
| `checkout_seconds` | Lấy mã nguồn |
| `cache_restore_seconds` | Khôi phục cache Maven; Jenkins dùng thẳng thư mục trên agent nên không có |
| `cache_save_seconds` | Lưu cache Maven, hoặc kiểm tra và bỏ qua khi đã trúng cache |
| `clean_docker_seconds` | Như trên, tính cho riêng bước này |
| `clean_maven_seconds` | Như trên, tính cho riêng bước này |
| `maven_downloads` | Như trên, tính cho riêng bước này |

- `setup_seconds`, `checkout_seconds`, `cache_restore_seconds`, `cache_save_seconds` đã nằm trong `duration_seconds`. Với GitHub và GitLab,
  bốn cột này chỉ chính xác tới giây.
- Log của Jenkins không tách được hai bước chạy song song, nên ở chế độ `parallel` ba cột cuối của `unit-test` và `static-analysis` để
  trống; tổng của cả lần chạy trong `runs_jenkins.csv` vẫn đúng.

## `log_times.csv`

Chỉ gồm các lần chạy tuần tự thành công của cả ba nền tảng: 129 lần, mỗi lần 6 bước, kể cả lần bỏ đi và warm-up. Ghép với `jobs_<platform>.csv` bằng
`platform`, `run_id`, `step`; muốn ra cùng số với `results/breakdown.csv` thì chỉ giữ 120 lần tính vào kết quả.

| Cột | Ý nghĩa |
|---|---|
| `platform`, `run_id`, `step` | Như trên |
| `maven_seconds` | Thời gian do chính Maven báo ở dòng `Total time`; trống ở `docker-image` và `deploy`. Từ 1 phút trở lên Maven chỉ báo tới giây |
| `artifact_seconds` | Thời gian tải lên, tải xuống artifact giữa các bước. Jenkins: `stash`, `unstash` và lưu báo cáo trên controller |
| `measured_seconds` | Phần của bước mà nền tảng ghi rõ đang làm gì: từ step đầu tới step cuối của GitHub, từ section đầu tới section cuối của GitLab nhưng trừ lúc mở và dừng container chạy script, tổng các thao tác của Jenkins |

- `duration_seconds` − `measured_seconds` là phần mở và đóng job nằm ngoài mọi thao tác được ghi lại.
- Mốc của step GitHub và section GitLab chỉ chính xác tới giây. Lúc mở và dừng container GitLab lấy từ mốc của từng dòng log, chính xác tới mili giây.

## `resources_<platform>.csv`

CPU tính theo phần trăm của cả máy: 100% là cả hai vCPU đều bận. RAM tính bằng MB (1 MB = 1024 × 1024 byte).

| Cột | Ý nghĩa |
|---|---|
| `platform` | Nền tảng chạy trên máy này |
| `sampled_at` | Lúc lấy mẫu; CPU là trung bình từ mẫu trước tới mẫu này |
| `host_cpu_percent` | CPU của cả máy ảo |
| `host_memory_used_mb` | RAM đã dùng của cả máy ảo (tổng trừ phần còn cấp phát được) |
| `host_memory_total_mb` | Tổng RAM của máy ảo |
| `runner_cpu_percent`, `runner_memory_mb` | Runner và job: hai runner GitHub; GitLab Runner và các container job; agent Jenkins |
| `controller_cpu_percent`, `controller_memory_mb` | Jenkins controller; hai nền tảng kia để trống vì phần điều phối nằm ở máy chủ của họ |
| `staging_cpu_percent`, `staging_memory_mb` | Ứng dụng đang chạy ở môi trường staging |
| `docker_engine_cpu_percent`, `docker_engine_memory_mb` | Docker Engine và containerd, gồm việc build, push, pull image |

- RAM của container không tính phần đệm file mà hệ điều hành thu hồi được.
- Container sống ngắn có thể mất phần CPU sau mẫu cuối cùng, nên tổng các nhóm có thể nhỏ hơn `host_cpu_percent`.
- Ghép với một lần chạy bằng cách lấy các mẫu có `sampled_at` nằm giữa `created_at` và `finished_at`.
