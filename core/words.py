"""Everything the owner reads, in the owner's language.

Russian is the master. Whole messages live in ``locales/ru.yaml``; short fixed
phrases stay where they are used and go through ``tr``, which looks them up by
their Russian text. ``locales/en.yaml`` covers both, so it is what a language
without its own words falls back to. Other languages are made by language.py.

Text for the model stays Russian: it answers in the owner's language by itself.
"""

import unicodedata

from agent import i18n_layers
from agent.i18n import get_language, t

MASTER = "ru"
PHRASE = "aegia.phrase."
# Single words understood in whatever language they come, besides the owner's own.
# "yes" is a consent: a word that means something else in another language is left out.
SPOKEN = {
    "yes": {"да", "yes", "sí", "sì", "oui", "sim", "ja", "evet", "igen", "ναι", "はい", "是", "是的", "네", "예", "نعم", "כן", "हाँ"},
    "no": {"нет", "no", "non", "nein", "não", "nee", "nej", "nei", "nie", "ne", "hayır", "nem", "όχι", "いいえ", "不", "不是",
           "아니요", "لا", "לא", "नहीं"},
    "day": {"день", "сегодня", "day", "today", "día", "dia", "hoy", "hoje", "jour", "tag", "heute", "giorno", "oggi", "dag", "gün",
            "dzień", "日", "今日", "今天", "天", "일", "오늘", "يوم", "יום"},
    "month": {"месяц", "month", "mes", "mês", "mois", "monat", "mese", "maand", "måned", "månad", "ay", "miesiąc", "місяць", "月",
              "今月", "本月", "월", "달", "شهر", "חודש"},
    "status": {"статус", "status", "estado", "statut", "stato", "stan", "durum", "状態", "状态", "상태", "الحالة"},
    "exit": {"выход", "exit", "salir", "sair", "quitter", "beenden", "esci", "wyjście", "çıkış", "終了", "退出", "종료", "خروج"},
}


def tr(text: str, /, **values) -> str:
    """A fixed Russian phrase in the owner's language; unknown text comes back as it is."""
    if get_language() != MASTER:
        found = t(PHRASE + text)
        if not found.startswith(PHRASE):
            text = found
    return text.format(**values) if values else text


def marked(text: str, phrase: str) -> bool:
    """Whether Aegia began this message with the phrase, in any language she has spoken here."""
    known = (pack.messages.get(PHRASE + phrase) for pack in i18n_layers.registered_packs())
    return text.startswith((phrase, *filter(None, known)))


def owner_word(name: str) -> str:
    """A word the owner types instead of pressing a button."""
    return t("aegia.button." + name).strip().casefold()


def means(name: str, text: str) -> bool:
    """Whether the whole text is that one word: in any language of the table, or in the owner's."""
    word = unicodedata.normalize("NFC", text).strip(" .!¡。！").casefold()
    if name == "yes" and word in SPOKEN["no"]:
        return False
    return word in SPOKEN[name] or word == owner_word(name + "_word")
