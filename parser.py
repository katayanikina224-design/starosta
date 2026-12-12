import io
import os
import re
from datetime import datetime
import requests
import pandas as pd
from bs4 import BeautifulSoup
from urllib.parse import urljoin

SUPABASE_URL = "https://" + "aofcmiravpvlbviqlhpj" + ".supabase.co"
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
BASE_URL = "https://altask.ru/index.php/staff"
HEADERS = {"User-Agent": "Mozilla/5.0"}

GROUP_HEADER_RE = re.compile(r"^[А-ЯЁA-Z]{2,}[\s\-]*\d{2,3}")
TEACHER_RE = re.compile(r"[А-ЯЁ][а-яё\-]+\s+[А-ЯЁ][.,]\s*[А-ЯЁ][.,]")


def clean_cell(val):
    s = re.sub(r"\s+", " ", str(val).strip())
    return "" if s.lower() in ("nan", "none") else s


def get_latest_days():
    resp = requests.get(BASE_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    days = []
    for a in soup.find_all("a", href=True):
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", a.get_text(strip=True))
        if m:
            iso_date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
            full_url = urljoin(BASE_URL, a["href"])
            if (iso_date, full_url) not in days:
                days.append((iso_date, full_url))
    return days[:7]


def find_excel_url(day_url):
    resp = requests.get(day_url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for tag in soup.find_all(string=re.compile(r"Дневное\s+отделение", re.I)):
        parent = tag.parent
        for _ in range(3):
            if not parent:
                break
            for a in parent.find_all("a", href=True):
                if "скачать" in a.get_text(strip=True).lower() or re.search(r"\.xlsx?$", a["href"], re.I):
                    return urljoin(day_url, a["href"])
            parent = parent.parent

    for a in soup.find_all("a", href=True):
        if re.search(r"\.xlsx?$", a["href"], re.I):
            return urljoin(day_url, a["href"])
    return None


def parse_group_schedule(excel_bytes, iso_date=None):
    sheets = pd.read_excel(io.BytesIO(excel_bytes), sheet_name=None, header=None)
    group_pattern = re.compile(r"исип[\s\-]*41\b", re.I)
    is_monday = False
    if iso_date:
        try:
            is_monday = datetime.strptime(iso_date, "%Y-%m-%d").weekday() == 0
        except ValueError:
            pass

    for _, df in sheets.items():
        df = df.fillna("")
        rows, cols = df.shape
        for r in range(rows):
            for c in range(cols):
                cell_val = clean_cell(df.iat[r, c])
                if not group_pattern.search(cell_val):
                    continue

                c_left = max(0, c - 4)
                c_right = min(cols, c + 5)

                # После шапки ИСИП-41 идёт 1 пустая строка (r+1), а пары начинаются с r+2.
                # Проверяем соседние столбцы, чтобы пустая 1-я пара у нашей группы не сдвигала сетку.
                start_r = r + 2
                if start_r < rows:
                    row_has_any = any(clean_cell(df.iat[start_r, cc]) for cc in range(c_left, c_right))
                    if not row_has_any and start_r + 1 < rows:
                        next_has_any = any(clean_cell(df.iat[start_r + 1, cc]) for cc in range(c_left, c_right))
                        if next_has_any:
                            start_r = r + 3

                lessons = []
                row_cursor = start_r

                for pair_idx in range(6):
                    if row_cursor >= rows:
                        break

                    # В понедельник для 3-4 курса между 2-й и 3-й парой идёт 1 строка «Разговоры о важном» (12:10–12:40)
                    if pair_idx == 2:
                        cur_text = clean_cell(df.iat[row_cursor, c])
                        teachers_here = sum(
                            1 for cc in range(c_left, c_right)
                            if TEACHER_RE.search(clean_cell(df.iat[row_cursor, cc]))
                        )
                        teachers_next = sum(
                            1 for cc in range(c_left, c_right)
                            if row_cursor + 1 < rows and TEACHER_RE.search(clean_cell(df.iat[row_cursor + 1, cc]))
                        )
                        if (teachers_here >= 2 and teachers_next == 0) or (
                            is_monday and cur_text and TEACHER_RE.search(cur_text) and teachers_next == 0
                        ):
                            if cur_text and not GROUP_HEADER_RE.match(cur_text):
                                lessons.append(f"РВ: Разговоры о важном — {cur_text}")
                            row_cursor += 1
                            if row_cursor >= rows:
                                break

                    subj = clean_cell(df.iat[row_cursor, c])
                    if subj and GROUP_HEADER_RE.match(subj):
                        break

                    teach = ""
                    if row_cursor + 1 < rows:
                        t_raw = clean_cell(df.iat[row_cursor + 1, c])
                        if t_raw and not GROUP_HEADER_RE.match(t_raw):
                            teach = t_raw

                    if subj:
                        line = f"{pair_idx + 1} пара: {subj}" + (f" — {teach}" if teach else "")
                        lessons.append(line)

                    row_cursor += 2

                if lessons:
                    return "\n".join(lessons)
    return None


def update_supabase(new_schedules):
    if not new_schedules:
        print("Новых расписаний для ИСиП-41 не найдено.")
        return

    api_url = f"{SUPABASE_URL}/rest/v1/app_data?id=eq.main"
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json"
    }
    res = requests.get(api_url, headers=headers, timeout=20)
    res.raise_for_status()
    rows = res.json()
    if not rows:
        return

    current_data = rows[0]["data"]
    sched = current_data.get("sched", {})
    changed = False

    for date_str, text in new_schedules.items():
        if sched.get(date_str) != text:
            sched[date_str] = text
            changed = True
            print(f"Обновлено расписание на {date_str}:\n{text}")

    if changed:
        current_data["sched"] = sched
        patch = requests.patch(api_url, headers=headers, json={"data": current_data}, timeout=20)
        patch.raise_for_status()
        print("База Supabase успешно обновлена!")


if __name__ == "__main__":
    found = {}
    for iso_date, day_url in get_latest_days():
        excel_url = find_excel_url(day_url)
        if not excel_url:
            continue
        file_resp = requests.get(excel_url, headers=HEADERS, timeout=30)
        if file_resp.ok:
            text = parse_group_schedule(file_resp.content, iso_date=iso_date)
            if text:
                found[iso_date] = text
    update_supabase(found)