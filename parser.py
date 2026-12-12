import io
import os
import re
import requests
import pandas as pd
from bs4 import BeautifulSoup
from urllib.parse import urljoin

SUPABASE_URL = "https://" + "aofcmiravpvlbviqlhpj" + ".supabase.co"
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
BASE_URL = "https://altask.ru/index.php/staff"
HEADERS = {"User-Agent": "Mozilla/5.0"}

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

def parse_group_schedule(excel_bytes):
    sheets = pd.read_excel(io.BytesIO(excel_bytes), sheet_name=None, header=None)
    group_pattern = re.compile(r"исип[\s\-]*41\b", re.I)

    for _, df in sheets.items():
        df = df.fillna("")
        rows, cols = df.shape
        for r in range(rows):
            for c in range(cols):
                cell_val = str(df.iat[r, c]).strip()
                if group_pattern.search(cell_val):
                    # В файле ААСК после шапки группы идёт пустая разделительная строка,
                    # а затем блоки по 2 строки на каждую пару: строка 1 = предмет, строка 2 = преподаватель и кабинет
                    lessons = []
                    pair_num = 1
                    rr = r + 1
                    while rr < min(r + 18, rows):
                        subj = str(df.iat[rr, c]).strip()
                        # Останавливаемся, если дошли до шапки следующего блока групп
                        if re.match(r"^[А-ЯЁA-Z]{2,}[\s\-]*\d{2,3}", subj):
                            break

                        if not subj or subj.lower() in ("nan", "none"):
                            rr += 1
                            continue

                        # Проверяем следующую строку — там преподаватель и кабинет (например: "Матвиенко А.А. 411")
                        teacher_room = ""
                        if rr + 1 < rows:
                            next_val = str(df.iat[rr + 1, c]).strip()
                            if next_val and not re.match(r"^[А-ЯЁA-Z]{2,}[\s\-]*\d{2,3}", next_val):
                                teacher_room = re.sub(r"\s+", " ", next_val)
                                rr += 1  # пропускаем строку преподавателя

                        subj_clean = re.sub(r"\s+", " ", subj)
                        if teacher_room:
                            lessons.append(f"{pair_num} пара: {subj_clean} — {teacher_room}")
                        else:
                            lessons.append(f"{pair_num} пара: {subj_clean}")
                        pair_num += 1
                        rr += 1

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
            text = parse_group_schedule(file_resp.content)
            if text:
                found[iso_date] = text
    update_supabase(found)
