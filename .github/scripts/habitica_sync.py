#!/usr/bin/env python3
"""学習記録を Habitica に反映する。

- 記録/     → 日課「QC2を10分」。記録がある日を達成にする
- README.md → To-Do「QC2復習」。復習日ごとに1件
- 計画.md   → To-Do「QC2手法」「QC2ボス戦」など。週と列ごとに1件

このスクリプトが作ったタスク(別名が qc2- で始まるもの)だけを扱う。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

API = "https://habitica.com/api/v3"
DELAY = 30  # Habitica の指針: 自動実行では呼び出しの間を30秒空ける
ROOT = Path(__file__).resolve().parents[2]

DAILY = "qc2-daily"
REVIEW = "qc2-review-"
QUEST = "qc2-quest-"
REVIEW_HEADER = ["復習日", "項目", "分野", "段階", "自信", "前回"]
PLAN_HEADER = ["期間", "手法", "実践", "過去問", "確認問題", "実務クエスト"]
DONE = "✅"

STUDY = "Claudeに「今日の勉強」と送る"
# priority は難易度。1 が「かんたん」、2 が「むずかしい」で報酬が2倍になる
KINDS = {
    "手法": {"alias": "method", "title": "QC2手法", "priority": 1, "notes": STUDY},
    "実践": {"alias": "practice", "title": "QC2実践", "priority": 1, "notes": STUDY},
    "過去問": {"alias": "past", "title": "QC2過去問", "priority": 1,
            "notes": "Claudeに「過去問」と送る"},
    "確認問題": {"alias": "boss", "title": "QC2ボス戦", "priority": 2,
             "notes": "Claudeに「確認問題」と送る。半分以上の正解で撃破。届かなければ翌週に再戦",
             "steps": ["半分以上正解する", "間違えた問を復習に入れる"]},
    "模擬試験": {"alias": "mock", "title": "QC2大ボス戦", "priority": 2,
             "notes": "90分で解いてから、Claudeに「過去問」と送る",
             "steps": ["手法と実践に分けて採点する", "誤答の解き直し日を決める"]},
    "実務クエスト": {"alias": "work", "title": "QC2実務クエスト", "priority": 2,
               "notes": "終わったらClaudeに結果を見せる。会社や製品の名前は書かない"},
}


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def read_table(text, header):
    """見出しが一致する表の行を返す。読めないときは止める(誤って消さないため)。"""
    lines = text.splitlines()
    for start, line in enumerate(lines):
        if line.startswith("|") and cells(line) == header:
            break
    else:
        raise ValueError(f"見出しが「{'、'.join(header)}」の表が見つかりません")
    rows = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        row = cells(line)
        if len(row) != len(header):
            raise ValueError(f"列の数が見出しと違います: {line}")
        rows.append(row)
    return rows


def read_exam(readme):
    found = re.search(r"試験日：(\d{4}-\d{2}-\d{2})", readme)
    if not found:
        raise ValueError("README.md に試験日が見つかりません")
    return date.fromisoformat(found[1])


def read_reviews(readme):
    """{復習日: [項目, ...]} を返す。"""
    reviews = {}
    for day, item, *_ in read_table(readme, REVIEW_HEADER):
        reviews.setdefault(date.fromisoformat(day).isoformat(), []).append(item)
    return reviews


def mark(text):
    """先頭の ✅ を外し、(項目, 終えたか) にする。"""
    return text.removeprefix(DONE).strip(), text.startswith(DONE)


def read_items(cell):
    """「✅A、B」を [(A, True), (B, False)] にする。かっこの中の「、」では分けない。"""
    items = []
    for part in re.split(r"、(?![^（]*）)", cell):
        text, done = mark(part.strip())
        past = re.fullmatch(r"(\d+)回 問(.+)", text)
        if past:  # 「36回 問✅1・2」は1問ずつに分ける
            for number, solved in map(mark, past[2].split("・")):
                items.append((f"第{past[1]}回 問{number}", done or solved))
        elif text != "なし":
            items.append((text, done))
    if any(not text or DONE in text for text, _ in items):
        raise ValueError(f"計画.md の項目が読めません(空欄か、✅ の位置違い): {cell}")
    return items


def read_quests(text, exam):
    """計画.md の表を、1マスにつき1件のクエストにする。"""
    quests = []
    for span, *row in read_table(text, PLAN_HEADER):
        days = re.fullmatch(r"(\d+)/(\d+)〜(\d+)/(\d+)", span)
        if not days:
            raise ValueError(f"計画.md の期間の形式が違います: {span}")
        # 表に年がないので、試験日までの1年の中の日付とみなす
        start, end = (d if d <= exam else d.replace(year=d.year - 1) for d in (
            date(exam.year, int(days[1]), int(days[2])),
            date(exam.year, int(days[3]), int(days[4]))))
        columns = dict(zip(PLAN_HEADER[1:], map(read_items, row)))
        columns["確認問題"] = [(f"確認問題（{t}）", done) for t, done in columns["確認問題"]]
        columns["模擬試験"] = [i for i in columns["過去問"] if "模擬試験" in i[0]]
        columns["過去問"] = [i for i in columns["過去問"] if "模擬試験" not in i[0]]
        for name, kind in KINDS.items():
            items = columns[name]
            if not items:
                continue
            finished = all(done for _, done in items)
            quests.append({
                "start": start.isoformat(),
                "end": end.isoformat(),
                "finished": finished,
                "items": items + [(step, finished) for step in kind.get("steps", [])],
                "todo": {
                    "alias": f"{QUEST}{start:%Y%m%d}-{kind['alias']}",
                    "text": f"{kind['title']} {span}",
                    "notes": kind["notes"],
                    "date": end.isoformat(),
                    "priority": kind["priority"],
                },
            })
    return quests


def habit_day(user, moment):
    """Habitica の1日の区切り(時差と開始時刻の設定)で数えた日付。"""
    pref = user["preferences"]
    shift = timedelta(minutes=-pref.get("timezoneOffset", 0), hours=-pref.get("dayStart", 0))
    return (moment.astimezone(timezone.utc) + shift).date().isoformat()


def plan_daily(user, tasks, records, now, exam):
    """日課への操作の一覧を (method, path, body) で返す。"""
    score = ("POST", f"/tasks/{DAILY}/score/up", None)
    dailies = [t for t in tasks if t["type"] == "daily"]
    daily = next((t for t in dailies if t.get("alias") == DAILY), None)
    today = habit_day(user, now)
    if today >= exam.isoformat():  # 試験が終わった後に HP が減らないようにする
        return [("DELETE", f"/tasks/{DAILY}", None)] if daily else []
    actions = []
    if daily is None:
        actions.append(("POST", "/tasks/user", {
            "type": "daily",
            "alias": DAILY,
            "text": "QC2を10分",
            "notes": f"{STUDY}。記録が保存されると、自動で達成になる",
            "frequency": "daily",
        }))
    # Habitica の日付は、アプリを開くまで前の日のまま進まない。達成は、その日付の分に付く
    shown = habit_day(user, datetime.fromisoformat(user["lastCron"]))
    done = bool(daily and daily["completed"])
    if not done and shown in records:
        actions.append(score)
        done = True
    # 日付を進めると、未達成の日課の分だけ HP が減る。これが達成済みで、ほかに日課がないときだけ進める
    if shown < today and done and all(t is daily for t in dailies):
        actions.append(("POST", "/cron", None))
        if today in records:
            actions.append(score)
    return actions


def plan_todos(reviews, quests, tasks, today, last_record):
    """To-Do への操作の一覧を (method, path, body) で返す。"""
    mine = {t["alias"]: t for t in tasks
            if (t.get("alias") or "").startswith((REVIEW, QUEST))}
    new, actions = [], []

    def match(todo, checklist, finished):
        """To-Do を todo と checklist の形にそろえ、終わっていれば達成にする。"""
        path = f"/tasks/{todo['alias']}"
        task = mine.get(todo["alias"])
        if task is None:
            new.append({"type": "todo", **todo, "checklist": checklist})
        elif task["text"] != todo["text"] or task["checklist"] != checklist:
            actions.append(("PUT", path, {
                "text": todo["text"], "date": todo["date"], "checklist": checklist}))
        if finished:  # 報酬は、チェック済みの項目の数だけ増える
            actions.append(("POST", f"{path}/score/up", None))

    days = {a.removeprefix(REVIEW) for a in mine if a.startswith(REVIEW)}
    for day in sorted(days | reviews.keys()):
        task = mine.get(REVIEW + day, {})
        rows = reviews.get(day, [])
        studied = day <= last_record
        if task.get("completed"):
            continue
        if not rows and not studied:
            if day > today:  # 予定が別の日に移った
                actions.append(("DELETE", f"/tasks/{REVIEW}{day}", None))
            continue
        # その日以降に学習していれば、表から消えた項目は復習済み
        old = task.get("checklist", [])
        checklist = [{**c, "completed": c["completed"] or c["text"] not in rows}
                     for c in old if studied or c["text"] in rows]
        checklist += [{"text": r, "completed": False}
                      for r in rows if r not in {c["text"] for c in old}]
        d = date.fromisoformat(day)
        match({
            "alias": REVIEW + day,
            "text": f"QC2復習 {d.month}/{d.day}（{len(checklist)}件）",
            "notes": STUDY,
            "date": day,
        }, checklist, finished=not rows)

    started = [q for q in quests if q["start"] <= today]
    for quest in started:
        task = mine.get(quest["todo"]["alias"])
        if task and task["completed"]:
            continue
        # 達成した To-Do は30日で Habitica から消える。終わった週の分は作り直さない
        if not task and quest["finished"] and quest["end"] < today:
            continue
        old = {c["text"]: c for c in (task or {}).get("checklist", [])}
        checklist = []
        for text, done in quest["items"]:
            item = old.get(text, {"text": text, "completed": False})
            checklist.append({**item, "completed": done or item["completed"]})
        match(quest["todo"], checklist, quest["finished"])
    for alias in sorted(mine.keys() - {q["todo"]["alias"] for q in started}):
        if alias.startswith(QUEST) and not mine[alias]["completed"]:  # 計画から消えた
            actions.append(("DELETE", f"/tasks/{alias}", None))

    if new:  # あとの物ほど上に並ぶので、逆順で渡す
        actions.insert(0, ("POST", "/tasks/user", new[::-1]))
    return actions


class Client:
    def __init__(self, user_id, token):
        self.headers = {
            "x-api-user": user_id,
            "x-api-key": token,
            "x-client": f"{user_id}-qc2sync",
            "Content-Type": "application/json",
            "User-Agent": "qc2sync",
        }
        self.called = False

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        for _ in range(3):
            if self.called:
                time.sleep(DELAY)
            self.called = True
            req = urllib.request.Request(API + path, data=data, headers=self.headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as res:
                    return json.load(res).get("data")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(float(e.headers.get("Retry-After") or 60))
                    continue
                if e.code == 401 and path.endswith("/score/up"):
                    return None  # 同期の途中で、先に手で達成にしていた
                # ログは公開されるので、応答の本文や ID は出さない
                try:
                    reason = json.load(e).get("error", "")
                except ValueError:
                    reason = ""
                raise SystemExit(f"Habitica API エラー: {method} HTTP {e.code} {reason}")
        raise SystemExit("Habitica API の回数制限で中止しました")


def main():
    user_id = os.environ.get("HABITICA_USER_ID", "").strip()
    token = os.environ.get("HABITICA_API_TOKEN", "").strip()
    if not user_id and not token:
        print("Habitica の Secrets が未設定なので何もしません")
        return
    if not user_id or not token:
        raise SystemExit("Habitica の Secrets が片方だけ設定されています")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    exam = read_exam(readme)
    reviews = read_reviews(readme)
    quests = read_quests((ROOT / "計画.md").read_text(encoding="utf-8"), exam)
    records = {p.stem for p in (ROOT / "記録").glob("*.md")
               if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)}
    now = datetime.now(timezone.utc)
    today = (now + timedelta(hours=9)).date().isoformat()  # 日本の日付

    client = Client(user_id, token)
    user = client.call("GET", "/user?userFields=lastCron")
    tasks = client.call("GET", "/tasks/user")
    tasks += client.call("GET", "/tasks/user?type=completedTodos")
    actions = plan_daily(user, tasks, records, now, exam)
    actions += plan_todos(reviews, quests, tasks, today, max(records, default=""))
    for method, path, body in actions:
        client.call(method, path, body)
        print(method, path, *([t["alias"] for t in body] if isinstance(body, list) else []))
    print(f"反映しました: {len(actions)} 件")


if __name__ == "__main__":
    main()
