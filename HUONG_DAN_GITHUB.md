# Bot GitHub tự chạy hằng ngày (không cần mở máy)

Bot nằm trong file `.github/workflows/ban-tin-hang-ngay.yml`. Mỗi sáng 06:30 (giờ Việt Nam) GitHub tự:
1. Quét 30 chủ đề (tin hôm qua), dịch bằng mô hình VinAI chạy ngay trên máy chủ GitHub.
2. Dựng trang web tĩnh vào thư mục `docs/` (có lưu trữ theo từng ngày).
3. Lưu lại vào kho. Bạn mở trang web GitHub Pages để đọc (điện thoại cũng được).

## Cách bật (làm một lần)
1. Tạo kho (repository) trên GitHub, tải toàn bộ thư mục này lên. KHÔNG tải `.venv`, `models`, `cache`, `exports` (đã khai báo trong `.gitignore`).
2. Vào kho > Settings > Pages > Source: "Deploy from a branch", Branch: `main`, thư mục `/docs`.
3. Vào tab Actions > "Ban tin hang ngay" > Run workflow để chạy thử lần đầu (lần đầu mất khoảng 30-60 phút vì phải tải và nén mô hình; các ngày sau nhanh hơn).

## Lưu ý
- GitHub Pages miễn phí chỉ hiện trang cho kho **công khai** (ai có link đều xem được tiêu đề + link bài). Kho riêng tư thì dữ liệu vẫn được lưu nhưng không có trang web.
- Chạy trên máy GitHub (không có card đồ họa) chậm hơn máy bạn, mỗi ngày khoảng 30-40 phút, nằm trong hạn mức miễn phí.
- Muốn đổi giờ chạy: sửa dòng `cron` trong file workflow (giờ UTC = giờ VN trừ 7).
