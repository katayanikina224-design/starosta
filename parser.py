import io
import re
import requests
import pandas as pd
from bs4 import BeautifulSoup
from urllib.parse import urljoin

SUPABASE_URL = "https://" + "aofcmiravpvlbviqlhpj" + ".supabase.co"
SUPABASE_KEY = "sb_publishable_" + "HGCU0-0qF_SOvJ8q27S5MA_jWvC-bT2"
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
    return days[:3]

def find_excel_url(day_url):
    resp = requests.get(day_url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    
    # Ищем ссылку "скачать" после "Дневное отделение"
    for tag in soup.find_all(string=re.compile(r"Дневное\s+отделение", re.I)):
        parent = tag.parent
        for _ in range(3):
            if not parent:
                break
            for a in parent.find_all("a", href=True):
                if "скачать" in a.get_text(strip=True).lower() or re.search(r"\.xlsx?$", a["href"], re.I):
                    return urljoin(day_url, a["href"])
            parent = parent.parent

    # Запасной вариант: первая ссылка на Excel на странице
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
                    lessons = []
                    # Ищем колонку с номерами пар слева
                    pair_col = 0
                    for pc in range(c):
                        col_sample = " ".join(str(df.iat[rr, pc]) for rr in range(r + 1, min(r + 12, rows)))
                        if re.search(r"\b[1-6]\b", col_sample):
                            pair_col = pc

                    for rr in range(r + 1, min(r + 18, rows)):
                        below_header = str(df.iat[rr, c]).strip()
                        # Останавливаемся, если началась шапка другой группы
                        if re.match(r"^[А-ЯЁ]{2,}[\s\-]*\d{2,3}", below_header):
                            break

                        pair_num = str(df.iat[rr, pair_col]).strip() if pair_col < c else ""
                        subj = below_header
                        room = str(df.iat[rr, c + 1]).strip() if c + 1 < cols else ""

                        # Игнорируем случайное попадание соседней группы в колонку кабинета
                        if re.match(r"^[А-ЯЁ]{2,}[\s\-]*\d{2,3}", room):
                            room = ""

                        if subj and subj.lower() not in ("nan", "none"):
                            prefix = f"{pair_num} пара: " if re.match(r"^[1-7](\s*пара)?$", pair_num, re.I) else ""
                            line = f"{prefix}{subj}" + (f" (каб. {room})" if room else "")
                            if not lessons or lessons[-1] != line:
                                lessons.append(line)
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
            print(f"Обновлено расписание на {date_str}")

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
