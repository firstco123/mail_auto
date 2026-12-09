"""
Operator-editable mail templates, read from the テンプレート sheet.

The client edits the 1st/2nd/3rd subject and body themselves; the system fills
the placeholders. Three rules shape this module:

1. An unset template is not an error. A blank row means "use the built-in text",
   so the feature can ship against an empty sheet without stopping any mail.

2. A set-but-broken template must never fall back silently. Quietly sending the
   previous wording would leave the client believing their edit was live while
   customers received something else, with no way to notice (client, 2026-10-07).
   Broken means stop, loudly.

3. Recovery needs no per-inquiry cleanup. Because sending stops *before* anything
   is recorded or sent, fixing the sheet is the whole repair — the next cycle
   proceeds normally. Nothing has to be re-queued by hand.
"""
from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

FIRST, SECOND, THIRD = "1st", "2nd", "3rd"
KINDS = (FIRST, SECOND, THIRD)

# An available room and an unavailable one call for genuinely different mails —
# one invites a viewing, the other reports the room is gone and offers
# alternatives — so each is edited separately rather than sharing a body with a
# switching placeholder (client, 2026-10-27).
VACANT, UNAVAILABLE, NO_ALTERNATIVES = "空室あり", "空室なし", "紹介物件なし"
# 紹介物件なし is a third variant because a mail that offers nothing is a
# different mail again: the 空室なし wording promises 「おすすめの物件をご紹介さ
# せていただきます」 immediately above the list, which reads as a broken promise
# when the list is empty (client, 2026-12-08). A blank row here does not fall
# back to the 空室なし wording — it falls back to built-in text written for the
# case where there is nothing to offer.
VACANCIES = (VACANT, UNAVAILABLE, NO_ALTERNATIVES)

SUBJECT_ROW = {(k, v): f"{k}メール_件名（{v}）" for k in KINDS for v in VACANCIES}
BODY_ROW = {(k, v): f"{k}メール_本文（{v}）" for k in KINDS for v in VACANCIES}

# Shared across every mail. Previously fixed in code, which made them
# uneditable even though they are auto-inserted into the body.
SIGNATURE_ROW = "署名"
OPT_OUT_ROW = "配信停止案内"


def vacancy_key(is_vacant) -> str:
    """Which variant applies, ignoring how many alternatives were found.

    Unknown vacancy is treated as unavailable, since that wording never asserts
    a room is still free. Kept for callers that only know the vacancy.
    """
    return VACANT if is_vacant else UNAVAILABLE


def variant_key(is_vacant, has_alternatives: bool = True) -> str:
    """Which of the three variants this mail needs.

    `has_alternatives` is what the search returned *for this mail*, not what an
    earlier mail found: every mail re-runs the selection, so a sequence can move
    between 空室なし and 紹介物件なし in either direction as rooms come and go.
    """
    if is_vacant:
        return VACANT
    return UNAVAILABLE if has_alternatives else NO_ALTERNATIVES

# What the operator may write. Anything else is a mistake, not a literal: a stray
# 「{物件名称}」 would otherwise reach a customer verbatim.
PLACEHOLDERS: dict[str, str] = {
    "顧客名": "お客様のお名前（「様」は自動では付きません）",
    "物件名": "お問い合わせ物件名",
    "物件URL": "物件ページのURL",
    "AI紹介文": "AIが生成する物件紹介文",
    # One placeholder for the whole property section, because its shape depends
    # on data the operator cannot see when editing: an available room becomes
    # 「◆お問い合わせ物件」, an unavailable one becomes the 「◆おすすめ物件」 list.
    "物件情報": "物件情報のまとまり（空室の場合はお問い合わせ物件、"
                "空室でない場合はおすすめ物件一覧に自動で切り替わります）",
    "最寄駅": "最寄駅（沿線名を含む）",
    "担当者名": "担当者名",
    "署名": "会社署名（住所・TEL等）",
    # Optional, and only to choose where the notice sits. Left out, it is placed
    # just above 署名; in business hours it resolves to nothing either way.
    "営業時間外案内": "営業時間外の案内文（営業時間内は自動的に消えます。"
                      "省略した場合は{署名}の直前に入ります）",
}

_TOKEN = re.compile(r"\{([^{}]*)\}")


@dataclass
class Template:
    kind: str
    subject: str
    body: str
    errors: list[str] = field(default_factory=list)
    vacancy: str = ""

    @property
    def is_valid(self) -> bool:
        return not self.errors

    @property
    def is_configured(self) -> bool:
        return bool(self.subject.strip() or self.body.strip())


# Full-width braces look identical enough to be typed by accident, and would
# otherwise pass unnoticed and reach a customer as literal 「｛物件名｝」.
_FULLWIDTH_BRACES = ("｛", "｝")


def _norm(text: str) -> str:
    """For comparison only. Never apply this to text that will be sent: NFKC
    rewrites the operator's typography — 「物件名：」 would go out as 「物件名:」."""
    return unicodedata.normalize("NFKC", str(text or ""))


def placeholder_help() -> list[list[str]]:
    """Rows describing every usable placeholder, written into the sheet itself."""
    return [[f"{{{name}}}", desc] for name, desc in PLACEHOLDERS.items()]


def validate(subject: str, body: str, kind: str = "") -> list[str]:
    """Everything wrong with one template, in Japanese, for the operator."""
    errors: list[str] = []
    label = f"{kind}メール" if kind else "テンプレート"

    if not str(body or "").strip():
        errors.append(f"{label}の本文が空です。")
    if not str(subject or "").strip():
        errors.append(f"{label}の件名が空です。")

    for where, text in (("件名", subject), ("本文", body)):
        text = str(text or "")      # raw: validation must judge what is sent
        if any(b in text for b in _FULLWIDTH_BRACES):
            errors.append(
                f"{label}の{where}に全角の｛｝が使われています。"
                f"差し込み項目は半角の {{ }} で記述してください。")
        # Unbalanced braces: count them rather than trusting the token regex,
        # which simply will not match 「{物件名」 and would let it through.
        if text.count("{") != text.count("}"):
            errors.append(
                f"{label}の{where}で、差し込み項目の括弧 {{ }} の数が合っていません。")
        for name in _TOKEN.findall(text):
            key = name.strip()
            if not key:
                errors.append(f"{label}の{where}に、中身が空の差し込み項目 {{}} があります。")
            elif key not in PLACEHOLDERS:
                allowed = "、".join(f"{{{k}}}" for k in PLACEHOLDERS)
                errors.append(
                    f"{label}の{where}の差し込み項目 {{{key}}} は使用できません。"
                    f"使用可能な項目：{allowed}")
    return errors


def render(text: str, context: dict[str, str]) -> str:
    """Substitute placeholders. Only validated templates should reach here.

    An unknown token is left untouched rather than raising: validation has
    already refused to send such a template, so reaching this point means the
    caller bypassed the gate, and losing the surrounding text would be worse.
    """
    def _sub(m: re.Match) -> str:
        key = m.group(1).strip()
        if key in context:
            return str(context[key] or "")
        if key in PLACEHOLDERS:
            return ""
        return m.group(0)

    # Raw text, deliberately not normalised — see _norm.
    return _TOKEN.sub(_sub, str(text or ""))


class TemplateStore:
    """Reads the テンプレート sheet and reports what may be used.

    Held in memory between refreshes; the caller decides how often to refresh
    (every poll cycle, so an edit is picked up within one interval).
    """

    def __init__(self, sheets, checker=None):
        self._sheets = sheets
        self._checker = checker
        self._templates: dict[tuple[str, str], Template] = {}
        self._signature: str = ""
        self._opt_out: str = ""
        self._shared_errors: list[str] = []
        self._read_error: str = ""
        # Verdicts keyed by text, so unchanged wording is not re-screened.
        self._screened: dict[str, list[str]] = {}
        self._check_unavailable: bool = False

    def check_unavailable(self) -> bool:
        """True when the AI judgement could not run on this refresh."""
        return self._check_unavailable

    # ── loading ─────────────────────────────────────────────────────────────

    def refresh(self) -> None:
        try:
            rows = self._sheets.read_templates()
            self._read_error = ""
        except Exception as e:
            # Keep whatever was loaded before and say so. An unreadable sheet
            # must not silently look like "nothing configured", which would
            # quietly revert the client to the built-in wording.
            self._read_error = f"テンプレートシートを読み取れません：{e}"
            logger.error("Could not read the テンプレート sheet: %s", e)
            return

        self._check_unavailable = False
        values = {str(r.get("テンプレート名", "")).strip(): str(r.get("内容", ""))
                  for r in rows}
        loaded: dict[tuple[str, str], Template] = {}
        for kind in KINDS:
            for vacancy in VACANCIES:
                subject = values.get(SUBJECT_ROW[(kind, vacancy)], "")
                body = values.get(BODY_ROW[(kind, vacancy)], "")
                tpl = Template(kind=kind, subject=subject, body=body,
                               vacancy=vacancy)
                if tpl.is_configured:
                    tpl.errors = validate(subject, body, f"{kind}（{vacancy}）")
                    tpl.errors += self._content_errors(tpl)
                loaded[(kind, vacancy)] = tpl
        self._templates = loaded

        self._signature = str(values.get(SIGNATURE_ROW, "") or "")
        self._opt_out = str(values.get(OPT_OUT_ROW, "") or "")
        self._shared_errors = self._validate_shared()

        broken = [f"{k}（{v}）" for (k, v), t in loaded.items()
                  if t.is_configured and not t.is_valid]
        if broken or self._shared_errors:
            logger.warning("Templates with errors: %s",
                           ", ".join(broken + list(self._shared_errors)))

    def _validate_shared(self) -> list[str]:
        """Check the signature and opt-out blocks.

        They take no placeholders: a signature containing {署名} would nest into
        itself, and both are plain blocks of company text.
        """
        errors: list[str] = []
        for label, text in (("署名", self._signature),
                            ("配信停止案内", self._opt_out)):
            if not text.strip():
                continue
            for name in _TOKEN.findall(text):
                errors.append(
                    f"{label}には差し込み項目（{{{name.strip()}}}）を使用できません。")
            if any(b in text for b in _FULLWIDTH_BRACES):
                errors.append(f"{label}に全角の｛｝が使われています。")
            if self._checker is not None:
                errors += self._screen(text, label)
        return errors

    def signature(self) -> str:
        """Operator's signature, or "" to use the built-in one."""
        return self._signature if self._signature.strip() else ""

    def opt_out(self) -> str:
        """Operator's 配信停止 notice, or "" to use the built-in one."""
        return self._opt_out if self._opt_out.strip() else ""

    def _content_errors(self, tpl: Template) -> list[str]:
        """Screen the operator's wording, caching the verdict by content.

        The cache matters: this used to re-screen all eight blocks on every poll
        cycle, around 1,150 AI calls a day for text that had not changed, which
        is what exhausted the API credit. Templates change a few times a month.
        """
        if self._checker is None:
            return []
        label = f"{tpl.kind}（{tpl.vacancy}）" if tpl.vacancy else tpl.kind
        return self._screen(f"{tpl.subject}\n{tpl.body}", f"{label}メール")

    def _screen(self, text: str, label: str) -> list[str]:
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if key in self._screened:
            return list(self._screened[key])
        try:
            result = self._checker.check(text)
        except Exception as e:
            logger.error("Could not screen %s: %s", label, e)
            return []

        if getattr(result, "check_failed", False):
            # Could not look, as opposed to looked and found something. Blocking
            # every mail because the API is unreachable would be a far worse
            # outcome than sending text the operator wrote and can see. The
            # keyword scan still ran, and its hits are reported below.
            self._check_unavailable = True
            logger.warning("AI judgement unavailable while screening %s", label)
            errors = ["NGワード：" + "、".join(h.word for h in result.ng_hits)] \
                if result.ng_hits else []
            if errors:
                errors = [f"{label}の文面に{errors[0]}が含まれています。"]
            return errors

        if result.is_clean:
            self._screened[key] = []
            return []
        reasons = []
        if result.ng_hits:
            reasons.append("NGワード：" + "、".join(h.word for h in result.ng_hits))
        if result.discriminatory:
            reasons.append(f"差別的表現の可能性：{result.discriminatory_reason}")
        if getattr(result, "complaint", False):
            reasons.append(f"苦情表現の可能性：{result.complaint_reason}")
        errors = [f"{label}の文面に問題が検出されました（{' / '.join(reasons)}）。"]
        self._screened[key] = errors
        return list(errors)

    # ── querying ────────────────────────────────────────────────────────────

    def usable(self, kind: str, vacancy: str = VACANT) -> Template | None:
        """The template to use, or None to fall back to the built-in text.

        None means *not configured*, never *broken* — callers must check
        `blocking_errors` first and refuse to send while anything is broken.
        """
        tpl = self._templates.get((kind, vacancy))
        if tpl is None or not tpl.is_configured or not tpl.is_valid:
            return None
        return tpl

    def blocking_errors(self, kind: str, vacancy: str | None = None) -> list[str]:
        """Why this mail must not be sent. Empty when it may go out.

        With no vacancy given, both variants are checked — used at intake, where
        the mail that will be needed is not yet known.
        """
        if self._read_error:
            return [self._read_error]
        errors = list(self._shared_errors)
        wanted = (vacancy,) if vacancy else VACANCIES
        for v in wanted:
            tpl = self._templates.get((kind, v))
            if tpl is not None and tpl.is_configured:
                errors += tpl.errors
        return errors

    def all_errors(self) -> dict[str, list[str]]:
        """Every problem across all mails, for the dashboard banner."""
        if self._read_error:
            return {"テンプレート": [self._read_error]}
        out = {f"{k}（{v}）": list(t.errors)
               for (k, v), t in self._templates.items()
               if t.is_configured and t.errors}
        if self._shared_errors:
            out["署名・配信停止案内"] = list(self._shared_errors)
        return out
