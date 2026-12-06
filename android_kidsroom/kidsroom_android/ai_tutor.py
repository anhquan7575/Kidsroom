from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from kidsroom_android.core import normalize_answer, normalize_superscripts_in_exam, replace_superscripts
from kidsroom_android.platform_android import create_ssl_context


GEMINI_MODELS = [
    ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (Mới nhất · Siêu tiết kiệm & Nhanh)"),
    ("gemini-3.5-flash", "Gemini 3.5 Flash (Cân bằng & Thông minh)"),
    ("gemini-3.5-pro", "Gemini 3.5 Pro (Chuyên sâu)"),
    ("gemini-2.5-flash", "Gemini 2.5 Flash"),
]

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

DEPRECATED_MODEL_FALLBACKS = {
    "gemini-2.5-flash-lite": "gemini-3.5-flash-lite",
    "gemini-2.0-flash": "gemini-3.5-flash-lite",
    "gemini-2.0-flash-lite": "gemini-3.5-flash-lite",
}


BUNDLED_AI_LESSONS: list[tuple[str, dict]] = [
    (
        "toan6-bai1-tap-hop",
        {
            "title": "Bài 1: Tập hợp và các phần tử của tập hợp",
            "subject": "Toán lớp 6",
            "visible": True,
            "target_questions": 10,
            "minutes": 15,
            "description": (
                "Kiến thức Toán lớp 6 - Bài 1: Tập hợp.\n"
                "- Khái niệm tập hợp, phần tử của tập hợp.\n"
                "- Ký hiệu thuộc (∈) và không thuộc (∉).\n"
                "- Hai cách mô tả tập hợp: Liệt kê các phần tử hoặc chỉ ra tính chất đặc trưng.\n"
                "- Tập hợp các số tự nhiên N = {0; 1; 2; 3; ...} và tập hợp các số tự nhiên khác 0 là N* = {1; 2; 3; ...}."
            ),
            "question_bank": [
                {
                    "kind": "choice",
                    "prompt": "Cho tập hợp A = {2; 4; 6; 8}. Khẳng định nào sau đây là ĐÚNG?",
                    "choices": ["A. 4 ∈ A", "B. 5 ∈ A", "C. 2 ∉ A", "D. 8 ∉ A"],
                    "correct": 0,
                    "explanation": "Vì số 4 có mặt trong danh sách các phần tử của tập hợp A = {2; 4; 6; 8} nên 4 ∈ A là đúng.",
                },
                {
                    "kind": "choice",
                    "prompt": "Tập hợp các chữ cái trong từ 'TOÁN HỌC' (viết không dấu 'TOAN HOC') gồm bao nhiêu phần tử?",
                    "choices": ["A. 7 phần tử", "B. 6 phần tử", "C. 8 phần tử", "D. 5 phần tử"],
                    "correct": 1,
                    "explanation": "Trong từ 'TOAN HOC', chữ O xuất hiện 2 lần nhưng trong tập hợp mỗi phần tử chỉ liệt kê 1 lần: {T; O; A; N; H; C}. Vậy có 6 phần tử.",
                },
                {
                    "kind": "short",
                    "prompt": "Tập hợp các số tự nhiên lớn hơn 3 và nhỏ hơn 8 có bao nhiêu phần tử? (Chỉ nhập số)",
                    "accepted": ["4", "4 phần tử"],
                    "explanation": "Các số tự nhiên lớn hơn 3 và nhỏ hơn 8 là: 4, 5, 6, 7. Vậy tập hợp có 4 phần tử.",
                },
                {
                    "kind": "choice",
                    "prompt": "Tập hợp N* là tập hợp các số tự nhiên khác 0. Khẳng định nào sau đây là ĐÚNG?",
                    "choices": ["A. 0 ∈ N*", "B. 0 ∉ N*", "C. 1 ∉ N*", "D. 2,5 ∈ N*"],
                    "correct": 1,
                    "explanation": "N* là tập hợp các số tự nhiên khác 0 ({1; 2; 3; ...}), nên số 0 không thuộc N* (0 ∉ N*).",
                },
                {
                    "kind": "short",
                    "prompt": "Cho tập hợp M = {x ∈ N | x < 5}. Hãy tính tổng tất cả các phần tử của tập hợp M.",
                    "accepted": ["10"],
                    "explanation": "Các số tự nhiên nhỏ hơn 5 là 0, 1, 2, 3, 4. Tổng của chúng là 0 + 1 + 2 + 3 + 4 = 10.",
                },
                {
                    "kind": "choice",
                    "prompt": "Viết tập hợp P các số tự nhiên lẻ nhỏ hơn 10 bằng cách liệt kê phần tử:",
                    "choices": [
                        "A. P = {1; 3; 5; 7; 9}",
                        "B. P = {0; 1; 3; 5; 7; 9}",
                        "C. P = {1; 3; 5; 7; 9; 11}",
                        "D. P = {2; 4; 6; 8}",
                    ],
                    "correct": 0,
                    "explanation": "Các số tự nhiên lẻ nhỏ hơn 10 lần lượt là 1, 3, 5, 7, 9 nên P = {1; 3; 5; 7; 9}.",
                },
                {
                    "kind": "short",
                    "prompt": "Cho tập hợp B = {10; 12; 14; 16; 18; 20}. Tập hợp B có bao nhiêu phần tử?",
                    "accepted": ["6", "6 phần tử"],
                    "explanation": "Đếm trực tiếp hoặc dùng công thức (20 - 10) : 2 + 1 = 6 phần tử.",
                },
                {
                    "kind": "choice",
                    "prompt": "Cách viết nào sau đây biểu diễn tập hợp các số tự nhiên lớn hơn hoặc bằng 5 và nhỏ hơn 9?",
                    "choices": [
                        "A. {5; 6; 7; 8}",
                        "B. {6; 7; 8}",
                        "C. {5; 6; 7; 8; 9}",
                        "D. {6; 7; 8; 9}",
                    ],
                    "correct": 0,
                    "explanation": "'Lớn hơn hoặc bằng 5' thì lấy cả số 5; 'nhỏ hơn 9' thì dừng ở số 8. Vậy tập hợp là {5; 6; 7; 8}.",
                },
                {
                    "kind": "short",
                    "prompt": "Số tự nhiên nhỏ nhất thuộc tập hợp N* là số nào?",
                    "accepted": ["1"],
                    "explanation": "N* = {1; 2; 3; ...} là tập hợp các số tự nhiên khác 0 nên số nhỏ nhất trong N* là 1.",
                },
                {
                    "kind": "choice",
                    "prompt": "Cho tập hợp K các chữ số xuất hiện trong số 2026. Tập hợp K là:",
                    "choices": [
                        "A. K = {2; 0; 2; 6}",
                        "B. K = {0; 2; 6}",
                        "C. K = {2; 6}",
                        "D. K = {20; 26}",
                    ],
                    "correct": 1,
                    "explanation": "Các chữ số tạo nên số 2026 là 2, 0 và 6. Mỗi phần tử chỉ viết một lần nên K = {0; 2; 6}.",
                },
            ],
        },
    ),
    (
        "toan6-bai2-luy-thua",
        {
            "title": "Bài 2: Lũy thừa với số mũ tự nhiên và Thứ tự thực hiện phép tính",
            "subject": "Toán lớp 6",
            "visible": True,
            "target_questions": 10,
            "minutes": 15,
            "description": (
                "Kiến thức Toán lớp 6 - Bài 2: Lũy thừa với số mũ tự nhiên và thứ tự thực hiện phép tính.\n"
                "- Định nghĩa lũy thừa bậc n của a: a^n = a . a ... a (n thừa số a, n ≠ 0).\n"
                "- Quy ước: a^1 = a; a^0 = 1 (với a ≠ 0).\n"
                "- Nhân hai lũy thừa cùng cơ số: a^m . a^n = a^(m+n).\n"
                "- Chia hai lũy thừa cùng cơ số: a^m : a^n = a^(m-n) (a ≠ 0, m >= n).\n"
                "- Thứ tự thực hiện phép tính: Ngoặc () -> [] -> {} ; Lũy thừa -> Nhân và Chia -> Cộng và Trừ."
            ),
            "question_bank": [
                {
                    "kind": "short",
                    "prompt": "Tính giá trị của lũy thừa 2³ + 3².",
                    "accepted": ["17"],
                    "explanation": "Ta có 2³ = 2 × 2 × 2 = 8 và 3² = 3 × 3 = 9. Vậy 2³ + 3² = 8 + 9 = 17.",
                },
                {
                    "kind": "choice",
                    "prompt": "Viết kết quả phép tính 5⁴ × 5² dưới dạng một lũy thừa:",
                    "choices": ["A. 5⁶", "B. 5⁸", "C. 5²", "D. 25⁶"],
                    "correct": 0,
                    "explanation": "Nhân hai lũy thừa cùng cơ số, ta giữ nguyên cơ số và cộng hai số mũ: 5⁴ × 5² = 5⁴⁺² = 5⁶.",
                },
                {
                    "kind": "choice",
                    "prompt": "Kết quả của phép chia 7⁸ : 7³ là:",
                    "choices": ["A. 7¹¹", "B. 7⁵", "C. 1⁵", "D. 7²⁴"],
                    "correct": 1,
                    "explanation": "Chia hai lũy thừa cùng cơ số, ta giữ nguyên cơ số và lấy số mũ bị chia trừ số mũ chia: 7⁸ : 7³ = 7⁸⁻³ = 7⁵.",
                },
                {
                    "kind": "short",
                    "prompt": "Tính giá trị biểu thức: 2026⁰ + 1¹⁰⁰.",
                    "accepted": ["2"],
                    "explanation": "Mọi số khác 0 mũ 0 đều bằng 1 (2026⁰ = 1), và 1 mũ bao nhiêu cũng bằng 1 (1¹⁰⁰ = 1). Vậy 1 + 1 = 2.",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm số tự nhiên x biết 2ˣ = 16.",
                    "accepted": ["4", "x = 4", "x=4"],
                    "explanation": "Vì 16 = 2 × 2 × 2 × 2 = 2⁴ nên 2ˣ = 2⁴, suy ra x = 4.",
                },
                {
                    "kind": "short",
                    "prompt": "Thực hiện phép tính: 18 - 12 : 3 × 2.",
                    "accepted": ["10"],
                    "explanation": "Thực hiện nhân chia từ trái sang phải trước: 12 : 3 = 4, rồi 4 × 2 = 8. Sau đó 18 - 8 = 10.",
                },
                {
                    "kind": "choice",
                    "prompt": "Trong biểu thức có các dấu ngoặc (), [], {}, thứ tự thực hiện phép tính đúng là:",
                    "choices": [
                        "A. () → [] → {}",
                        "B. {} → [] → ()",
                        "C. [] → () → {}",
                        "D. Thực hiện ngoặc nào trước cũng được",
                    ],
                    "correct": 0,
                    "explanation": "Quy tắc thứ tự thực hiện trong ngoặc là từ trong ra ngoài: Ngoặc tròn () trước, rồi đến ngoặc vuông [], cuối cùng là ngoặc nhọn {}.",
                },
                {
                    "kind": "short",
                    "prompt": "Tính giá trị biểu thức: 4 × 5² - 3² × 2.",
                    "accepted": ["82"],
                    "explanation": "Tính lũy thừa trước: 5² = 25, 3² = 9. Sau đó nhân: 4 × 25 = 100 và 9 × 2 = 18. Cuối cùng trừ: 100 - 18 = 82.",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm số tự nhiên x, biết: 3ˣ⁺¹ = 27.",
                    "accepted": ["2", "x = 2", "x=2"],
                    "explanation": "Ta có 27 = 3³, nên 3ˣ⁺¹ = 3³. Suy ra x + 1 = 3, vậy x = 2.",
                },
                {
                    "kind": "short",
                    "prompt": "Tính giá trị của biểu thức: 100 : [30 - (15 + 5)].",
                    "accepted": ["10"],
                    "explanation": "Tính trong ngoặc tròn trước: 15 + 5 = 20. Ngoặc vuông: 30 - 20 = 10. Cuối cùng: 100 : 10 = 10.",
                },
            ],
        },
    ),
    (
        "toan6-bai3-chia-het-uoc-boi",
        {
            "title": "Bài 3: Quan hệ chia hết, Số nguyên tố, ƯCLN và BCNN",
            "subject": "Toán lớp 6",
            "visible": True,
            "target_questions": 10,
            "minutes": 15,
            "description": (
                "Kiến thức Toán lớp 6 - Bài 3: Dấu hiệu chia hết, Số nguyên tố, Ước chung lớn nhất (ƯCLN) và Bội chung nhỏ nhất (BCNN).\n"
                "- Dấu hiệu chia hết cho 2 (tận cùng 0, 2, 4, 6, 8), cho 5 (tận cùng 0, 5), cho 3 và 9 (tổng các chữ số chia hết cho 3 hoặc 9).\n"
                "- Số nguyên tố là số tự nhiên lớn hơn 1, chỉ có 2 ước là 1 và chính nó (ví dụ: 2, 3, 5, 7, 11, 13...).\n"
                "- Ước chung lớn nhất (ƯCLN) và Bội chung nhỏ nhất (BCNN)."
            ),
            "question_bank": [
                {
                    "kind": "choice",
                    "prompt": "Trong các số sau, số nào là số nguyên tố chẵn duy nhất?",
                    "choices": ["A. 0", "B. 2", "C. 4", "D. 6"],
                    "correct": 1,
                    "explanation": "Số 2 là số nguyên tố nhỏ nhất và cũng là số nguyên tố chẵn duy nhất vì các số chẵn lớn hơn 2 đều chia hết cho 2.",
                },
                {
                    "kind": "choice",
                    "prompt": "Số nào sau đây chia hết cho cả 2, 3, 5 và 9?",
                    "choices": ["A. 1250", "B. 1350", "C. 1450", "D. 1550"],
                    "correct": 1,
                    "explanation": "1350 có tận cùng là 0 nên chia hết cho 2 và 5; tổng các chữ số 1 + 3 + 5 + 0 = 9 chia hết cho 9 (và 3).",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm Ước chung lớn nhất của 12 và 18: ƯCLN(12, 18) bằng bao nhiêu?",
                    "accepted": ["6"],
                    "explanation": "Các ước của 12 là {1, 2, 3, 4, 6, 12}, của 18 là {1, 2, 3, 6, 9, 18}. Ước chung lớn nhất là 6.",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm Bội chung nhỏ nhất của 4 và 6: BCNN(4, 6) bằng bao nhiêu?",
                    "accepted": ["12"],
                    "explanation": "4 = 2², 6 = 2 × 3 nên BCNN(4, 6) = 2² × 3 = 12.",
                },
                {
                    "kind": "short",
                    "prompt": "Tập hợp các ước tự nhiên của 10 có bao nhiêu phần tử?",
                    "accepted": ["4", "4 phần tử"],
                    "explanation": "Các ước tự nhiên của 10 là: 1, 2, 5, 10. Vậy có 4 phần tử.",
                },
                {
                    "kind": "choice",
                    "prompt": "Trong các số 11; 15; 21; 27, số nào là số nguyên tố?",
                    "choices": ["A. 11", "B. 15", "C. 21", "D. 27"],
                    "correct": 0,
                    "explanation": "15, 21, 27 đều chia hết cho 3 nên là hợp số. Chỉ có 11 là số nguyên tố (chỉ chia hết cho 1 và 11).",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm chữ số x để số 25x chia hết cho cả 2 và 5.",
                    "accepted": ["0", "x = 0", "x=0"],
                    "explanation": "Số chia hết cho cả 2 và 5 phải có chữ số tận cùng bằng 0. Vậy x = 0.",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm chữ số a để số 4a5 chia hết cho 9.",
                    "accepted": ["0", "9", "0 hoặc 9", "a = 0", "a = 9"],
                    "explanation": "Tổng các chữ số là 4 + a + 5 = 9 + a. Để chia hết cho 9 thì a = 0 hoặc a = 9.",
                },
                {
                    "kind": "choice",
                    "prompt": "Cho tổng S = 15 + 30 + 45. Không cần tính tổng, khẳng định nào sau đây ĐÚNG?",
                    "choices": [
                        "A. S chia hết cho 15",
                        "B. S không chia hết cho 5",
                        "C. S không chia hết cho 3",
                        "D. S chia hết cho 10",
                    ],
                    "correct": 0,
                    "explanation": "Vì cả 3 số hạng 15, 30, 45 đều chia hết cho 15 nên theo tính chất chia hết của một tổng, S chia hết cho 15.",
                },
                {
                    "kind": "short",
                    "prompt": "Phân tích số 20 ra thừa số nguyên tố, ta được 2² × a. Hỏi số nguyên tố a là bao nhiêu?",
                    "accepted": ["5", "a = 5", "a=5"],
                    "explanation": "Vì 20 = 4 × 5 = 2² × 5 nên a = 5.",
                },
            ],
        },
    ),
    (
        "toan6-bai4-so-nguyen-hinh-hoc",
        {
            "title": "Bài 4: Số nguyên và Hình học trực quan (Chu vi, Diện tích)",
            "subject": "Toán lớp 6",
            "visible": True,
            "target_questions": 10,
            "minutes": 15,
            "description": (
                "Kiến thức Toán lớp 6 - Bài 4: Số nguyên và Hình học phẳng.\n"
                "- Tập hợp số nguyên Z = {..., -2, -1, 0, 1, 2, ...}, thứ tự trên trục số, số đối.\n"
                "- Phép cộng, trừ, nhân, chia số nguyên và quy tắc dấu ngoặc.\n"
                "- Công thức chu vi và diện tích của: hình vuông, hình chữ nhật, hình bình hành, hình thoi, hình thang cân."
            ),
            "question_bank": [
                {
                    "kind": "short",
                    "prompt": "Tìm số đối của số nguyên -15.",
                    "accepted": ["15", "+15"],
                    "explanation": "Số đối của -15 là 15 (vì -15 + 15 = 0).",
                },
                {
                    "kind": "choice",
                    "prompt": "Trong các khẳng định sau về so sánh hai số nguyên, khẳng định nào ĐÚNG?",
                    "choices": ["A. -10 > -5", "B. -8 < -3", "C. 0 < -2", "D. -1 > 0"],
                    "correct": 1,
                    "explanation": "Trên trục số, -8 nằm bên trái -3 (hoặc trong hai số nguyên âm, số nào có phần số tự nhiên lớn hơn thì nhỏ hơn) nên -8 < -3.",
                },
                {
                    "kind": "short",
                    "prompt": "Tính kết quả của phép cộng hai số nguyên âm: (-12) + (-8).",
                    "accepted": ["-20"],
                    "explanation": "Muốn cộng hai số nguyên âm, ta cộng hai phần số tự nhiên (12 + 8 = 20) rồi đặt dấu '-' trước kết quả: -20.",
                },
                {
                    "kind": "short",
                    "prompt": "Một hình vuông có độ dài cạnh là 6 cm. Diện tích hình vuông đó bằng bao nhiêu cm²? (Chỉ nhập số)",
                    "accepted": ["36", "36 cm2", "36 cm²"],
                    "explanation": "Diện tích hình vuông bằng cạnh nhân cạnh: 6 × 6 = 36 (cm²).",
                },
                {
                    "kind": "short",
                    "prompt": "Một hình chữ nhật có chiều dài 8 cm và chiều rộng 5 cm. Chu vi hình chữ nhật đó là bao nhiêu cm?",
                    "accepted": ["26", "26 cm"],
                    "explanation": "Chu vi hình chữ nhật = 2 × (chiều dài + chiều rộng) = 2 × (8 + 5) = 26 (cm).",
                },
                {
                    "kind": "short",
                    "prompt": "Hình thoi có độ dài hai đường chéo là 6 cm và 8 cm. Diện tích hình thoi đó bằng bao nhiêu cm²?",
                    "accepted": ["24", "24 cm2", "24 cm²"],
                    "explanation": "Diện tích hình thoi bằng tích hai đường chéo chia 2: (6 × 8) : 2 = 24 (cm²).",
                },
                {
                    "kind": "short",
                    "prompt": "Tính tích của hai số nguyên âm: (-5) × (-6).",
                    "accepted": ["30", "+30"],
                    "explanation": "Tích của hai số nguyên âm là một số nguyên dương: (-5) × (-6) = +(5 × 6) = 30.",
                },
                {
                    "kind": "choice",
                    "prompt": "Hình bình hành có độ dài đáy là a và chiều cao tương ứng là h. Công thức tính diện tích S của hình bình hành là:",
                    "choices": [
                        "A. S = a × h",
                        "B. S = (a × h) : 2",
                        "C. S = 2 × (a + h)",
                        "D. S = a + h",
                    ],
                    "correct": 0,
                    "explanation": "Diện tích hình bình hành bằng độ dài đáy nhân với chiều cao tương ứng: S = a × h.",
                },
                {
                    "kind": "short",
                    "prompt": "Tìm số nguyên x, biết: x - (-10) = 4.",
                    "accepted": ["-6", "x = -6", "x=-6"],
                    "explanation": "Ta có x - (-10) = x + 10 = 4, suy ra x = 4 - 10 = -6.",
                },
                {
                    "kind": "short",
                    "prompt": "Một hình thang có hai đáy dài 6 m và 10 m, chiều cao 5 m. Diện tích hình thang đó là bao nhiêu m²?",
                    "accepted": ["40", "40 m2", "40 m²"],
                    "explanation": "Diện tích hình thang = (đáy lớn + đáy nhỏ) × chiều cao : 2 = (10 + 6) × 5 : 2 = 40 (m²).",
                },
            ],
        },
    ),
]


def validate_ai_question(question: object) -> dict:
    if not isinstance(question, dict):
        raise ValueError("Câu hỏi AI phải là một đối tượng từ điển.")
    question = normalize_superscripts_in_exam(question)
    prompt = question.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Câu hỏi AI cần có nội dung (prompt).")
    kind = question.get("kind", "short")
    explanation = question.get("explanation") or question.get("solution") or ""
    if not isinstance(explanation, str):
        explanation = str(explanation)
    result = {
        "kind": kind,
        "prompt": prompt.strip(),
        "explanation": explanation.strip(),
    }
    if kind == "choice":
        choices = question.get("choices")
        if (
            not isinstance(choices, list)
            or not 2 <= len(choices) <= 10
            or any(not isinstance(c, str) or not c.strip() for c in choices)
        ):
            raise ValueError("Câu trắc nghiệm cần từ 2 đến 10 lựa chọn.")
        correct = question.get("correct")
        if type(correct) is not int or not 0 <= correct < len(choices):
            raise ValueError("Đáp án đúng của câu trắc nghiệm không hợp lệ.")
        result["choices"] = [c.strip() for c in choices]
        result["correct"] = correct
    elif kind == "short":
        accepted = question.get("accepted")
        if isinstance(accepted, str):
            accepted = [accepted]
        if not isinstance(accepted, list) or not accepted or any(
            not isinstance(a, str) or not normalize_answer(a) for a in accepted
        ):
            raise ValueError("Câu trả lời ngắn cần ít nhất một đáp án được chấp nhận.")
        clean_accepted = []
        for item in accepted:
            clean = item.strip()
            converted = replace_superscripts(clean)
            if converted not in clean_accepted:
                clean_accepted.append(converted)
            if clean not in clean_accepted:
                clean_accepted.append(clean)
        result["accepted"] = clean_accepted
    else:
        raise ValueError("Chỉ hỗ trợ loại câu hỏi 'choice' (trắc nghiệm) hoặc 'short' (trả lời ngắn).")
    return result


def validate_ai_question_bank(questions: object) -> list[dict]:
    if not isinstance(questions, list):
        raise ValueError("Ngân hàng câu hỏi phải là một danh sách.")
    return [validate_ai_question(q) for q in questions]


def extract_document_text(path: Path, max_chars: int = 25_000) -> str:
    """Đọc nội dung tài liệu (.txt, .md, .json) để làm ngữ cảnh cho Gemini tạo câu hỏi."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("Không tìm thấy tệp tài liệu.")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            text = path.read_text(encoding="utf-16")
        except UnicodeDecodeError as error:
            raise ValueError(f"Không thể đọc tệp văn bản (hãy chọn tệp UTF-8 .txt hoặc .md): {error}") from None
    text = text.strip()
    if not text:
        raise ValueError("Tệp tài liệu đang trống.")
    return text[:max_chars]


def _extract_json_payload(raw_text: str) -> object:
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Try finding outermost [...] or {...}
        for start_char, end_char in (("[", "]"), ("{", "}")):
            start = text.find(start_char)
            end = text.rfind(end_char)
            if start != -1 and end != -1 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except json.JSONDecodeError:
                    continue
        raise ValueError("Phản hồi từ Gemini không đúng định dạng JSON.") from None


def call_gemini_api(
    api_key: str,
    prompt: str,
    *,
    model: str = DEFAULT_GEMINI_MODEL,
    system_instruction: str = "",
    temperature: float = 0.4,
    timeout: int = 45,
) -> str:
    api_key = (api_key or "").strip()
    if not api_key:
        raise ValueError(
            "Chưa thiết lập Gemini API Key. Hãy nhờ cha mẹ nhập Gemini API Key trong phần Quản lý -> Học với AI."
        )
    model = (model or DEFAULT_GEMINI_MODEL).strip()
    if model.startswith("models/"):
        model = model[len("models/") :]
    model = DEPRECATED_MODEL_FALLBACKS.get(model, model)

    payload: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    context = create_ssl_context()

    def _send(target_model: str) -> dict:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(target_model)}:generateContent?key={urllib.parse.quote(api_key)}"
        )
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        resp_data = _send(model)
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            err_json = json.loads(error.read().decode("utf-8", errors="ignore"))
            detail = err_json.get("error", {}).get("message", "")
        except Exception:
            pass
        # Automatically retry with recommended model or DEFAULT_GEMINI_MODEL on 404
        if error.code == 404:
            recommended_match = re.search(r"models/(gemini-[a-zA-Z0-9._-]+)", detail)
            fallback_model = (
                recommended_match.group(1)
                if recommended_match
                else (DEFAULT_GEMINI_MODEL if model != DEFAULT_GEMINI_MODEL else "")
            )
            if fallback_model and fallback_model != model:
                try:
                    resp_data = _send(fallback_model)
                except Exception:
                    raise ValueError(
                        f"Lỗi kết nối Gemini API (HTTP 404): {detail or error.reason}"
                    ) from None
            else:
                raise ValueError(
                    f"Lỗi kết nối Gemini API (HTTP 404): {detail or error.reason}"
                ) from None
        elif error.code in (400, 401, 403):
            raise ValueError(
                f"Gemini API từ chối yêu cầu (Mã {error.code}). Hãy kiểm tra lại API Key hoặc Model. {detail}".strip()
            ) from None
        elif error.code == 429:
            raise ValueError(
                "Đã vượt giới hạn lượt gọi Gemini API (Rate Limit 429). Hãy đợi một chút rồi thử lại."
            ) from None
        else:
            raise ValueError(f"Lỗi kết nối Gemini API (HTTP {error.code}): {detail or error.reason}") from None
    except urllib.error.URLError as error:
        raise ValueError(f"Không thể kết nối mạng tới Gemini API: {error.reason}") from None
    except TimeoutError:
        raise ValueError("Kết nối tới Gemini API bị quá thời gian chờ (Timeout).") from None

    candidates = resp_data.get("candidates") or []
    if not candidates:
        raise ValueError("Gemini API không trả về câu trả lời nào.")
    parts = candidates[0].get("content", {}).get("parts") or []
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        raise ValueError("Phản hồi từ Gemini API rỗng.")
    return text


def generate_question_batch(
    api_key: str,
    lesson: dict,
    count: int = 12,
    *,
    model: str = DEFAULT_GEMINI_MODEL,
    avoid_prompts: list[str] | None = None,
) -> list[dict]:
    """
    Chiến lược tối ưu chi phí #1:
    Tạo một lô (batch) từ 10-20 câu hỏi cùng lúc chỉ với 1 lần gọi Gemini API duy nhất,
    dựa trên nội dung bài học / sách giáo khoa cha mẹ đã cung cấp hoặc kiến thức chuẩn của bài học.
    Sau đó lưu vào SQLite để học sinh làm bài tức thì mà không tốn API cho từng câu lẻ.
    """
    count = max(1, min(30, int(count)))
    title = lesson.get("title", "")
    subject = lesson.get("subject", "Toán lớp 6")
    description = (lesson.get("description") or "").strip()
    avoid_section = ""
    if avoid_prompts:
        sample_avoid = avoid_prompts[-15:]
        avoid_section = (
            "\nKHÔNG lặp lại các câu hỏi đã có sau đây (hãy đổi số liệu hoặc khía cạnh hỏi khác):\n"
            + "\n".join(f"- {p}" for p in sample_avoid)
        )

    system_instruction = (
        "Bạn là gia sư AI thân thiện, chuyên biên soạn bài tập chuẩn chương trình giáo dục phổ thông Việt Nam. "
        "Hãy luôn trả về kết quả dưới dạng mảng JSON hợp lệ, ngôn ngữ tiếng Việt rõ ràng, dễ hiểu với học sinh."
    )
    prompt = f"""Hãy tạo danh sách gồm đúng {count} câu hỏi bài tập cho học sinh theo thông tin bài học sau:
- Môn học: {subject}
- Tên bài học: {title}
- Nội dung / Tài liệu kiến thức trọng tâm:
{description if description else f"Kiến thức chuẩn theo sách giáo khoa Việt Nam về chủ đề '{title}' ({subject})."}
{avoid_section}

YÊU CẦU QUAN TRỌNG VỀ ĐỊNH DẠNG JSON:
Trả về một mảng JSON (JSON Array) gồm {count} phần tử. Xen kẽ giữa câu trắc nghiệm ("kind": "choice") và câu tự tính điền kết quả ngắn ("kind": "short"):
1. Nếu "kind" là "choice":
   - "prompt": Nội dung câu hỏi rõ ràng.
   - "choices": Mảng gồm 4 chuỗi lựa chọn ["A. ...", "B. ...", "C. ...", "D. ..."].
   - "correct": Số nguyên từ 0 đến 3 chỉ vị trí đáp án đúng (0 là A, 1 là B, 2 là C, 3 là D).
   - "explanation": Lời giải thích từng bước thật dễ hiểu, thân thiện để giảng bài nếu học sinh làm sai.
2. Nếu "kind" là "short":
   - "prompt": Đề bài yêu cầu học sinh tính toán và nhập kết quả ngắn gọn (ưu tiên đáp án là một con số hoặc biểu thức ngắn để máy chấm chính xác 100%).
   - "accepted": Mảng các chuỗi đáp án đúng được chấp nhận (ví dụ: ["15", "x = 15", "15 cm"]).
   - "explanation": Lời giải thích từng bước chi tiết để học sinh hiểu cách làm.
"""
    raw = call_gemini_api(
        api_key,
        prompt,
        model=model,
        system_instruction=system_instruction,
        temperature=0.5,
    )
    parsed = _extract_json_payload(raw)
    if isinstance(parsed, dict):
        for key in ("questions", "question_bank", "items", "data"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("Gemini không trả về danh sách câu hỏi hợp lệ.")
    valid_questions = []
    for item in parsed:
        try:
            valid_questions.append(validate_ai_question(item))
        except ValueError:
            continue
    if not valid_questions:
        raise ValueError("Các câu hỏi do Gemini tạo không đúng cấu trúc yêu cầu.")
    return valid_questions


def check_answer_locally(question: dict, student_answer: object) -> tuple[bool | None, str]:
    """
    Chiến lược tối ưu chi phí #2:
    Chấm điểm ngay trên máy (0 tốn token API) cho câu trắc nghiệm và các đáp án trả lời ngắn khớp mẫu.
    Trả về (is_correct, explanation).
    Nếu câu trả lời ngắn không khớp mẫu nhưng học sinh viết lời giải dài/khác dạng, trả về (None, "")
    để có thể nhờ AI chấm hoặc giải thích thêm nếu cần.
    """
    kind = question.get("kind")
    explanation = question.get("explanation", "")
    if kind == "choice":
        if type(student_answer) is not int or student_answer < 0:
            raise ValueError("Em hãy chọn một đáp án trước khi kiểm tra nhé!")
        is_correct = student_answer == question["correct"]
        correct_text = question["choices"][question["correct"]]
        if is_correct:
            msg = f"Chính xác! Đáp án đúng là: {correct_text}."
            if explanation:
                msg += f"\n\nGiải thích thêm: {explanation}"
            return True, msg
        msg = f"Chưa đúng rồi! Đáp án đúng của câu này là: {correct_text}."
        if explanation:
            msg += f"\n\nHướng dẫn giải:\n{explanation}"
        return False, msg

    if kind == "short":
        if not isinstance(student_answer, str) or not student_answer.strip():
            raise ValueError("Em hãy nhập câu trả lời hoặc kết quả bài làm trước khi kiểm tra nhé!")
        norm_student = normalize_answer(student_answer)
        norm_student_sup = normalize_answer(replace_superscripts(student_answer))
        accepted_norms = set()
        for acc in question.get("accepted", []):
            accepted_norms.add(normalize_answer(acc))
            accepted_norms.add(normalize_answer(replace_superscripts(acc)))
        # Also strip common prefixes like "x =", "đáp số:" for numeric comparison
        stripped_student = re.sub(r"^(x\s*=|đáp\s*án\s*:?|kết\s*quả\s*:?)\s*", "", norm_student).strip()
        if (
            norm_student in accepted_norms
            or norm_student_sup in accepted_norms
            or stripped_student in accepted_norms
        ):
            msg = f"Tuyệt vời! Kết quả '{student_answer.strip()}' hoàn toàn chính xác."
            if explanation:
                msg += f"\n\nCách làm chuẩn:\n{explanation}"
            return True, msg
        return False, ""

    raise ValueError("Loại câu hỏi không hợp lệ.")


def evaluate_and_explain_with_ai(
    api_key: str,
    lesson: dict,
    question: dict,
    student_answer: str,
    *,
    model: str = DEFAULT_GEMINI_MODEL,
) -> dict:
    """
    Khi học sinh trả lời câu hỏi tự tính ('short') không khớp với đáp án mẫu:
    - Nếu không có API key hoặc lỗi mạng: Dùng ngay lời giải có sẵn trong `question["explanation"]`
      và tạo một câu hỏi biến thể từ ngân hàng.
    - Nếu có API key: Gửi 1 yêu cầu siêu ngắn gọn tới Gemini để:
      1) Kiểm tra xem cách viết khác của học sinh có thực sự đúng về mặt toán học không (ví dụ 1/2 và 0.5).
      2) Nếu sai, chỉ ra chỗ nhầm của học sinh, giải thích cặn kẽ dễ hiểu, và sinh ngay 1 câu hỏi tương tự
         (cùng dạng toán nhưng đổi số liệu) để học sinh làm lại.
    """
    accepted_str = ", ".join(question.get("accepted", []))
    base_explanation = question.get("explanation", "")
    prompt = f"""Học sinh đang học bài "{lesson.get('title', '')}" ({lesson.get('subject', 'Toán')}).
Câu hỏi hiện tại: {question['prompt']}
Đáp án chuẩn của hệ thống: {accepted_str}
Lời giải chuẩn: {base_explanation}
Câu trả lời của học sinh: "{student_answer}"

Hãy đóng vai gia sư AI ân cần, kiểm tra câu trả lời của học sinh và trả về một đối tượng JSON với cấu trúc sau:
{{
  "correct": true hoặc false (true nếu câu trả lời của học sinh thực chất ĐÚNG về mặt toán học dù cách viết khác đáp án mẫu; false nếu học sinh làm SAI),
  "feedback": "Lời nhận xét và giải thích chi tiết từng bước bằng tiếng Việt dễ hiểu cho học sinh. Nếu học sinh sai, hãy chỉ nhẹ nhàng lỗi sai và hướng dẫn cách giải đúng.",
  "similar_question": {{
    "kind": "short",
    "prompt": "Một câu hỏi mới TƯƠNG TỰ câu vừa rồi (cùng dạng toán nhưng đổi số liệu khác) để học sinh luyện lại",
    "accepted": ["đáp án đúng 1", "đáp án đúng 2"],
    "explanation": "Lời giải chi tiết cho câu hỏi tương tự này"
  }}
}}"""
    raw = call_gemini_api(
        api_key,
        prompt,
        model=model,
        temperature=0.3,
    )
    parsed = _extract_json_payload(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Phản hồi chấm bài từ Gemini không hợp lệ.")
    is_correct = bool(parsed.get("correct", False))
    feedback = str(parsed.get("feedback") or base_explanation or "").strip()
    similar_q = None
    if not is_correct and isinstance(parsed.get("similar_question"), dict):
        try:
            similar_q = validate_ai_question(parsed["similar_question"])
        except ValueError:
            similar_q = None
    return {
        "correct": is_correct,
        "feedback": feedback,
        "similar_question": similar_q,
    }
