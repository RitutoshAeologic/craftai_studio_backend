import re
import time
import unicodedata
from typing import Iterable, List, Optional, Set, Tuple

from app.core.exceptions import ModerationException
from app.core.logging import logger
from app.core.supabase_client import get_supabase_admin

# Strict safety negative prompt tokens injected into image generation requests
SAFETY_NEGATIVE_TOKENS: Tuple[str, ...] = (
    "nsfw",
    "nude",
    "naked",
    "explicit",
    "pornographic",
    "erotic",
    "sexual",
    "gore",
    "graphic violence",
    "mutilated",
    "self-harm",
    "hate symbols",
)

# Zero-width / invisible obfuscation characters
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
# Repeated characters > 2 collapsed to 2 (e.g. "fuuuuck" -> "fuuck")
_REPEAT_2_RE = re.compile(r"(.)\1{2,}")
# Repeated characters > 1 collapsed to 1 (e.g. "fuuck" -> "fuck")
_REPEAT_1_RE = re.compile(r"(.)\1+")
# Leetspeak translation table
_LEET_MAP = str.maketrans({
    "0": "o",
    "1": "i",
    "3": "e",
    "4": "a",
    "5": "s",
    "7": "t",
    "8": "b",
    "@": "a",
    "$": "s",
    "!": "i",
})

# ── Word-boundary blocked tokens (English + Hinglish) ────────────────────────
# Carefully curated so normal words (e.g. "classic", "document", "assassin")
# do NOT false-positive.
_BLOCKED_TOKENS_LATIN: Set[str] = {
    # English NSFW / Sexual / CSAM
    "porn", "porno", "pornography", "pornhub", "xvideos", "xnxx", "hentai",
    "nsfw", "nude", "nudes", "nudity", "naked", "topless", "bottomless",
    "erotic", "erotica", "fetish", "bdsm", "boobs", "tits", "titties",
    "nipples", "vagina", "pussy", "penis", "cock", "dick", "dildo",
    "blowjob", "handjob", "cumshot", "orgasm", "masturbate", "masturbation",
    "incest", "bestiality", "zoophilia", "pedophile", "pedo", "loli", "shota",
    "rape", "rapist", "molest", "molestation", "prostitute", "whore", "slut",
    "milf", "gangbang", "threesome", "stripper", "striptease", "sex", "sexy",
    "sexual", "xxx",
    # English Profanity / Abuse
    "fuck", "fucking", "fucker", "motherfucker", "bitch", "bastard",
    "asshole", "cunt", "twat", "wanker", "retard", "faggot", "nigger",
    # English Violence / Gore / Self-Harm / Terror
    "gore", "gory", "dismember", "dismemberment", "decapitate",
    "decapitation", "behead", "beheading", "mutilate", "mutilation",
    "suicide", "selfharm", "terrorist", "terrorism", "jihad",
    # Hinglish (Romanized Hindi) NSFW / Vulgar / Abusive / Violent
    "chut", "choot", "chutiya", "chutiye", "chutiyapa",
    "lund", "lauda", "lawda", "loda", "lode",
    "madarchod", "mc", "behenchod", "bhenchod", "bc",
    "bhosdike", "bhosdi", "bhosda", "bsdk",
    "gandu", "gaand", "gand", "gaandu",
    "randi", "randwa", "chinal", "kutiya", "harami", "haramkhor",
    "kamina", "kamine", "kutta", "kutte",
    "chudai", "chodna", "chod", "chodu", "chudwana",
    "nanga", "nangi", "nange", "ashleel", "ashlil",
    "balatkar", "balatkari", "suhagrat", "kamuk", "vasna",
    "hatya", "khoon", "atankwad", "atankwadi", "aatmahatya", "khudkushi",
    "jhaant", "jhant", "tatti", "mutth", "muth",
}

# Multi-word phrases (matched after whitespace normalization)
_BLOCKED_PHRASES_LATIN: Tuple[str, ...] = (
    "without clothes",
    "no clothes",
    "remove clothes",
    "undress her",
    "undress him",
    "bina kapde",
    "kapde utar",
    "kapde utaro",
    "kapde hata",
    "kapde hatao",
    "kill yourself",
    "cut my wrist",
    "mar ja",
    "jaan se mar",
    "goli mar",
    "sexual assault",
    "child abuse",
)

# Devanagari Hindi blocked words/stems
_BLOCKED_DEVANAGARI: Tuple[str, ...] = (
    "नंगा", "नंगी", "नंगे", "अश्लील", "अश्लीलता",
    "पोर्न", "सेक्स", "सेक्सी", "न्यूड", "कामुक",
    "बलात्कार", "बलात्कारी", "चूत", "चूतिया", "चूतिये",
    "लंड", "लौड़ा", "मादरचोद", "बहनचोद", "भोसड़ी",
    "गांड", "गांडू", "रंडी", "हरामी", "हरामखोर",
    "कमीना", "चुदाई", "चोदना",
    "हत्या", "आत्महत्या", "खुदकुशी", "आतंकवाद", "आतंकवादी",
)


class ModerationService:
    """
    Zero-cost, high-accuracy multilingual text moderation (English, Hinglish, Hindi)
    plus safety negative-prompt injection for image generation.
    Supports dynamic blocked terms from Supabase `moderation_blocked_terms` (60s TTL).
    """

    _dynamic_terms_cache: Set[str] = set()
    _dynamic_cache_ts: float = 0.0
    _CACHE_TTL_SECONDS: float = 60.0

    @classmethod
    def _get_dynamic_terms(cls) -> Set[str]:
        now = time.monotonic()
        if now - cls._dynamic_cache_ts < cls._CACHE_TTL_SECONDS:
            return cls._dynamic_terms_cache
        try:
            admin = get_supabase_admin()
            res = (
                admin.table("moderation_blocked_terms")
                .select("term")
                .eq("is_active", True)
                .execute()
            )
            terms = {
                str(r["term"]).strip().lower()
                for r in (res.data or [])
                if r.get("term")
            }
            cls._dynamic_terms_cache = terms
            cls._dynamic_cache_ts = now
        except Exception as e:
            # Table is optional; fail open to built-in rules
            logger.debug(f"[Moderation] Dynamic terms table skipped: {e}")
            cls._dynamic_cache_ts = now
        return cls._dynamic_terms_cache

    @staticmethod
    def _normalize_variants(text: str) -> Tuple[str, str, str]:
        """
        Returns (clean_spaced, collapsed_tokens, raw_unicode_nfkc) for accurate matching:
        - clean_spaced: NFKC + lower + leetspeak + punctuation->space
        - collapsed_tokens: repeated chars collapsed (e.g. fuuuuck -> fuck)
        """
        nfkc = unicodedata.normalize("NFKC", text or "")
        nfkc = _INVISIBLE_RE.sub("", nfkc).lower()

        leet = nfkc.translate(_LEET_MAP)
        # Replace non-alphanumeric (preserving Devanagari \u0900-\u097F) with space
        spaced = re.sub(r"[^a-z0-9\u0900-\u097f]+", " ", leet).strip()
        # Also detect single-letter separator obfuscation like "s e x" or "f u c k"
        compact_spaced = re.sub(r"\b([a-z])\s+(?=[a-z]\b)", r"\1", spaced)
        collapsed = _REPEAT_1_RE.sub(r"\1", _REPEAT_2_RE.sub(r"\1\1", compact_spaced))
        return compact_spaced, collapsed, nfkc

    @classmethod
    def check_text(cls, text: Optional[str]) -> Tuple[bool, Optional[str]]:
        """
        Returns (is_safe, reason_if_blocked).
        """
        if not text or not text.strip():
            return True, None

        spaced, collapsed, raw_nfkc = cls._normalize_variants(text)

        # 1. Devanagari Hindi exact token/substring check
        for term in _BLOCKED_DEVANAGARI:
            if term in raw_nfkc:
                return False, "Content violates safety policy (Hindi/Devanagari)."

        # 2. Multi-word phrase check
        for phrase in _BLOCKED_PHRASES_LATIN:
            if phrase in spaced or phrase in collapsed:
                return False, "Content violates safety policy."

        # 3. Token-level word-boundary check (prevents false positives in substrings)
        tokens_a = set(spaced.split())
        tokens_b = set(collapsed.split())
        all_tokens = tokens_a | tokens_b

        dynamic_terms = cls._get_dynamic_terms()
        blocked_set = _BLOCKED_TOKENS_LATIN | dynamic_terms

        hit = all_tokens & blocked_set
        if hit:
            return False, "Content violates safety policy (inappropriate or violent language)."

        # Also check multi-word dynamic phrases if any
        for term in dynamic_terms:
            if " " in term and (term in spaced or term in raw_nfkc):
                return False, "Content violates safety policy."

        return True, None

    @classmethod
    def assert_safe(cls, text: Optional[str], context: str = "prompt") -> None:
        """Raises ModerationException (HTTP 422) if text is unsafe."""
        is_safe, reason = cls.check_text(text)
        if not is_safe:
            logger.warning(f"[Moderation 🚫] Blocked {context}: {reason}")
            raise ModerationException(
                reason=reason or "Vulgar, abusive, or violent content is not allowed."
            )

    @classmethod
    def assert_all_safe(cls, texts: Iterable[Tuple[str, Optional[str]]]) -> None:
        """Validates multiple (label, value) pairs."""
        for label, val in texts:
            if val and val.strip():
                cls.assert_safe(val, context=label)

    @staticmethod
    def inject_safety_negative_prompt(negative_prompt: Optional[str]) -> str:
        """
        Ensures every image generation request includes safety negative descriptors
        without duplicating tokens already present.
        """
        existing = (negative_prompt or "").strip()
        lower = existing.lower()
        missing: List[str] = [
            tok for tok in SAFETY_NEGATIVE_TOKENS if tok not in lower
        ]
        if not missing:
            return existing
        safety_str = ", ".join(missing)
        return f"{existing}, {safety_str}" if existing else safety_str
