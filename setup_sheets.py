# -*- coding: utf-8 -*-
"""
One-time Google Sheets setup.

Creates every worksheet tab the system expects, with the correct header row,
and seeds the NGワード and 設定 sheets with sensible defaults.

Idempotent: existing tabs are left in place (headers ensured only when the tab
is empty). Safe to run more than once.

Usage:
    python setup_sheets.py
"""
from __future__ import annotations
import io
import os
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

import gspread
from google.oauth2.service_account import Credentials

from src.core.models import Inquiry

# Force UTF-8 output on Windows (avoids cp932 encode errors)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

load_dotenv()
ROOT = Path(__file__).parent

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

# Header rows for every tab (keys match settings.yaml → sheets.names)
_HEADERS: dict[str, list[str]] = {
    "inquiries": Inquiry.sheets_headers(),
    "ng_words": ["ワード", "カテゴリ", "適用段階", "判定方式"],
    "templates": ["テンプレート名", "内容"],
    "send_log": ["送信日時", "問い合わせID", "宛先", "件名", "Message-ID", "メール種別",
                 "本文"],
    "followup_log": ["日時", "問い合わせID", "追客種別", "結果"],
    "review_log": ["日時", "問い合わせID", "理由", "検出ワード"],
    "config": ["設定キー", "値", "説明"],
    "suppression": ["メールアドレス", "登録日時", "理由"],
}

# Seed NGワード — starter set; the operator can edit freely in the sheet
_NG_SEED = [
    ["クレーム", "クレーム系"],
    ["弁護士", "契約・法的関連"],
    ["訴訟", "契約・法的関連"],
    ["水漏れ", "修繕・設備トラブル"],
    ["故障", "修繕・設備トラブル"],
    ["返金", "返金・金銭関連"],
    ["至急", "緊急性"],
    ["緊急", "緊急性"],
    ["審査", "審査・保証会社関連"],
    ["外国人不可", "差別的表現"],
]

# Seed 設定 — auto-send stays OFF until explicitly enabled after full testing
# Every row the operator is expected to adjust. The code carries the same
# defaults, so a missing row changes nothing — these exist so the values are
# visible and editable rather than buried in a deploy.
_CONFIG_SEED = [
    ["ファーストメール自動送信", "false",
     "trueにすると新規反響へのファーストメールを自動送信します。"
     "セカンド・サードメールはこの設定の対象外で、営業時間内に自動送信されます"],
    ["全自動送信停止", "false",
     "緊急停止です。trueにすると、ファースト・セカンド・サードのすべてが"
     "自動送信されなくなり、個別の設定より優先されます。"
     "この設定が読み取れない場合も停止として扱います"],
    ["営業時間外案内文",
     "※現在営業時間外のため、お問い合わせへの個別のご回答につきましては、"
     "翌営業日以降に順次対応させていただきます。何卒ご了承ください。",
     "営業時間外に送信されるメールの末尾（署名の直前）に自動で付加されます。"
     "空欄にすると付加されません。テンプレート内に{営業時間外案内}と記載すると"
     "その位置に入ります"],
    ["スコア下限_単身型", "100", "単身型のおすすめ物件に必要な最低スコア"],
    ["スコア下限_ファミリー型", "100", "ファミリー型のおすすめ物件に必要な最低スコア"],
    ["スコア下限_デザイナーズ型", "120", "デザイナーズ型のおすすめ物件に必要な最低スコア"],
    ["賃料許容範囲_パーセント", "20",
     "お問い合わせ物件の賃料から上下何％までを紹介対象とするか（1〜100）"],
    ["専有面積下限_単身型_パーセント", "70",
     "単身型で、お問い合わせ物件の専有面積の何％以上を紹介対象とするか（0〜100）"],
    ["専有面積下限_ファミリー型_パーセント", "80",
     "ファミリー型で、お問い合わせ物件の専有面積の何％以上を紹介対象とするか（0〜100）"],
    ["専有面積下限_デザイナーズ型_パーセント", "70",
     "デザイナーズ型で、お問い合わせ物件の専有面積の何％以上を紹介対象とするか（0〜100）。"
     "デザイナーズ型は間取りの制限を設けないため、広さのみで判定します"],
    ["最大紹介件数", "3", "1通のメールで紹介する物件の最大件数（0〜10／0で紹介なし）"],
    ["物件未特定時の動作", "要確認",
     "お問い合わせ物件を特定できない場合の動作。「要確認」で送信を保留、"
     "「中立文面」で物件名を断定しない文面を送信します"],
]


def load_cfg() -> dict:
    with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def main() -> None:
    cfg = load_cfg()
    names: dict = cfg["sheets"]["names"]
    sid = os.environ["SPREADSHEET_ID"]

    creds = Credentials.from_service_account_file("service_account.json", scopes=_SCOPES)
    gc = gspread.authorize(creds)
    ss = gc.open_by_key(sid)
    print(f"Opened spreadsheet: {ss.title}")

    existing = {ws.title: ws for ws in ss.worksheets()}

    for key, title in names.items():
        headers = _HEADERS.get(key)
        if headers is None:
            continue

        if title in existing:
            ws = existing[title]
            print(f"  exists  : {title}")
        else:
            ws = ss.add_worksheet(title=title, rows=200, cols=max(20, len(headers)))
            print(f"  created : {title}")

        # Ensure header row when the tab is empty
        first_cell = ws.acell("A1").value
        if not first_cell:
            ws.append_row(headers, value_input_option="RAW")
            print(f"            header set ({len(headers)} cols)")

            if key == "ng_words":
                ws.append_rows(_NG_SEED, value_input_option="RAW")
                print(f"            seeded {len(_NG_SEED)} NG words")
            elif key == "config":
                ws.append_rows(_CONFIG_SEED, value_input_option="RAW")
                print(f"            seeded {len(_CONFIG_SEED)} config row(s)")

    # Remove the default empty tab if it is still present and now redundant
    default = existing.get("シート1") or existing.get("Sheet1")
    if default is not None and len(ss.worksheets()) > 1:
        if not (default.acell("A1").value):
            ss.del_worksheet(default)
            print("  removed : default empty tab")

    print("\nDone. Tabs now present:")
    for ws in ss.worksheets():
        print(f"  - {ws.title}")


if __name__ == "__main__":
    main()
