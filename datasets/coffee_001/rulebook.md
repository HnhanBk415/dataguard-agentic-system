# Coffee Chain 001 — Reconciliation Rulebook (Human Reference Only)

> Lưu ý: File Markdown này chỉ là tài liệu nghiệp vụ tham khảo cho quản trị viên.
> Hệ thống chỉ thực thi các quy tắc đã được admin phê duyệt trong `backend/configs/business_rules.yaml`.

1. **R01:** Đơn hàng chỉ chuyển sang `Paid` khi tổng phân bổ đã xác minh bằng đúng số tiền phải thu và không có blocker.
2. **R02:** Không bao giờ sửa hoặc xóa giao dịch nguồn (`source_records`, file gốc).
3. **R03:** Khớp chỉ dựa vào số tiền/ngày mà không có mã đơn hoặc bảng kê quyết toán chỉ được tạo `review_case`, không tự động phân bổ.
4. **R04:** Tổng phân bổ của một thanh toán không vượt quá số tiền hiệu lực đã xác nhận.
5. **R05:** Tổng phân bổ cho một đơn hàng không vượt quá tổng tiền phải thu.
6. **R06:** Mọi thao tác đọc và ghi phải nằm trong đúng chi nhánh của phiên và tác vụ.
7. **R07:** Mọi cạnh phân bổ phải có bằng chứng hợp lệ và chưa bị thu hồi.
8. **R08:** Nhiều dòng xuất trùng cùng `provider_txn_id` chỉ đại diện cho 1 thanh toán chuẩn, không nhân đôi tiền.
