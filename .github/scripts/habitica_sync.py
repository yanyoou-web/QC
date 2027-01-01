#!/usr/bin/env python3
"""README.md の復習予定を Habitica の To-Do に反映する。

復習日ごとに To-Do を1件作り、項目はチェックリストにする。
このスクリプトが作った To-Do(別名が qc2-review- で始まるもの)だけを扱う。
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
PREFIX = "qc2-review-"
DELAY = 30  # Habitica の指針: 自動実行では呼び出しの間を30秒空ける
HEADER = ["復習日", "項目", "分野", "段階", "自信", "前回"]
ROOT = Path(__file__).resolve().parents[2]


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def read_schedule(text):
    """{復習日: [項目, ...]} を返す。表が読めないときは止める(誤って消さないため)。"""
    lines = text.splitlines()
    for start, line in enumerate(lines):
        if line.startswith("|") and cells(line) == HEADER:
            break
    else:
        raise ValueError("README.md の復習予定の表が見つかりません")
    schedule = {}
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        row = cells(line)
        if len(row) != len(HEADER) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row[0]):
            raise ValueError("復習予定の行の形式が違います")
        date.fromisoformat(row[0])
        schedule.setdefault(row[0], []).append(row[1])
    return schedule


def title(day, items):
    d = date.fromisoformat(day)
    return f"QC2復習 {d.month}/{d.day}（{len(items)}件）"


def plan(schedule, tasks, today, last_record):
    """必要な操作の一覧を (method, path, body) で返す。"""
    mine = {t["alias"][len(PREFIX):]: t for t in tasks
            if (t.get("alias") or "").startswith(PREFIX)}
    actions = []
    for day, items in sorted(schedule.items()):
        task = mine.get(day)
        if task is None:
            actions.append(("POST", "/tasks/user", {
                "type": "todo",
                "alias": PREFIX + day,
                "text": title(day, items),
                "notes": "Claudeに「今日の勉強」と送る",
                "date": day,
                "checklist": [{"text": i, "completed": False} for i in items],
            }))
            continue
        if task.get("completed"):
            continue
        old = {c["text"]: c.get("completed", False) for c in task.get("checklist", [])}
        if sorted(old) != sorted(items) or task.get("text") != title(day, items):
            actions.append(("PUT", f"/tasks/{task['id']}", {
                "text": title(day, items),
                "checklist": [{"text": i, "completed": old.get(i, False)} for i in items],
            }))
    for day, task in sorted(mine.items()):
        if day in schedule or task.get("completed"):
            continue
        if day <= last_record:   # その日以降に学習した → 完了にする
            actions.append(("POST", f"/tasks/{task['id']}/score/up", None))
        elif day > today:        # 予定が別の日に移った → 自動で作った分を消す
            actions.append(("DELETE", f"/tasks/{task['id']}", None))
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
    schedule = read_schedule((ROOT / "README.md").read_text(encoding="utf-8"))
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    records = [p.stem for p in (ROOT / "記録").glob("*.md")
               if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)]
    client = Client(user_id, token)
    tasks = client.call("GET", "/tasks/user?type=todos")
    tasks += client.call("GET", "/tasks/user?type=completedTodos")
    actions = plan(schedule, tasks, today, max(records, default=""))
    for action in actions:
        client.call(*action)
    print(f"反映しました: {len(actions)} 件")


if __name__ == "__main__":
    main()
