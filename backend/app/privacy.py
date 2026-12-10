"""Local PII detection; raw text is never sent to a remote recognizer."""

import os
import re
import secrets
import threading
from functools import lru_cache
from html import escape


class PrivacyError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def analyzer():
    try:
        import spacy
        from presidio_analyzer import (
            AnalyzerEngine,
            Pattern,
            PatternRecognizer,
            RecognizerRegistry,
        )
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        models = [
            {"lang_code": "ru", "model_name": "ru_core_news_sm"},
            {"lang_code": "en", "model_name": "en_core_web_sm"},
        ]
        # Avoid Presidio's automatic model download on sensitive/offline paths.
        if not all(spacy.util.is_package(m["model_name"]) for m in models):
            raise PrivacyError("PRIVACY_MODELS_MISSING")
        engine = NlpEngineProvider(
            nlp_configuration={"nlp_engine_name": "spacy", "models": models}
        ).create_engine()
        registry = RecognizerRegistry(supported_languages=["ru", "en"])
        registry.load_predefined_recognizers(languages=["ru", "en"], nlp_engine=engine)
        # Built-in email validation refreshes a suffix list over HTTP. Our
        # local email pattern below does not require DNS or external lists.
        registry.remove_recognizer("EmailRecognizer")
        patterns = [
            ("EMAIL_ADDRESS", r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", 0.95),
            ("PHONE_NUMBER", r"(?<!\w)(?:\+\d[\d ()-]{8,}\d)(?!\w)", 0.9),
            ("RU_PASSPORT", r"\b\d{2}\s?\d{2}\s?\d{6}\b", 0.85),
            ("RU_SNILS", r"\b\d{3}-\d{3}-\d{3}\s?\d{2}\b", 0.95),
            ("BANK_ACCOUNT", r"\b\d{20}\b", 0.9),
        ]
        for lang in ("ru", "en"):
            for entity, regex, score in patterns:
                registry.add_recognizer(
                    PatternRecognizer(
                        supported_entity=entity,
                        supported_language=lang,
                        patterns=[Pattern(entity, regex, score)],
                    )
                )
        return AnalyzerEngine(
            nlp_engine=engine, registry=registry, supported_languages=["ru", "en"]
        )
    except PrivacyError:
        raise
    except Exception:
        raise PrivacyError("PRIVACY_UNAVAILABLE") from None


LOCK = threading.Lock()


@lru_cache(maxsize=512)
def common_role(text):
    """An occupational common noun is not a person's proper name."""
    from .bpmn.coverage import _morphology

    words = re.findall(r"[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)*", text)
    if not words or re.sub(r"[А-Яа-яЁё\s-]+", "", text):
        return False
    parsed = [_morphology().parse(w)[0] for w in words]
    if any(
        {"Name", "Surn", "Patr", "Geox", "Orgn", "Trad"} & set(p.tag.grammemes)
        for p in parsed
    ):
        return False
    return all(
        p.is_known and p.tag.POS in {"NOUN", "ADJF", "ADJS"} for p in parsed
    ) and any(p.tag.POS == "NOUN" and p.tag.animacy == "anim" for p in parsed)


class PrivacyFilter:
    def __init__(self, mapping=None, detector=None):
        self.mapping = dict(mapping or {})
        self.detector = detector
        self.prefix = "PII_" + secrets.token_hex(4)

    def mask(self, text):
        detector = self.detector or analyzer()
        languages = (
            ["ru", "en"]
            if re.search(r"[а-яА-ЯёЁ]", text) and re.search(r"[A-Za-z]", text)
            else ["ru" if re.search(r"[а-яА-ЯёЁ]", text) else "en"]
        )
        with LOCK:
            spans = [
                span
                for language in languages
                for span in detector.analyze(
                    text=text, language=language, score_threshold=0.45
                )
                if span.entity_type not in {"ORGANIZATION", "DATE_TIME"}
                and not (
                    language == "en"
                    and span.entity_type in {"PERSON", "LOCATION"}
                    and re.search(r"[А-Яа-яЁё]", text[span.start : span.end])
                )
            ]
        protected = [
            (m.start(), m.end())
            for token in self.mapping
            for m in re.finditer(re.escape(token), text)
        ]
        spans = [
            span
            for span in spans
            if not any(
                span.start < end and span.end > start for start, end in protected
            )
        ]
        spans = [
            span
            for span in spans
            if not (
                span.entity_type == "PERSON"
                and common_role(text[span.start : span.end])
            )
        ]
        # Resolve overlaps by longest span, then confidence, before replacement.
        accepted = []
        for item in sorted(spans, key=lambda x: (-(x.end - x.start), -x.score)):
            if not any(
                item.start < old.end and item.end > old.start for old in accepted
            ):
                accepted.append(item)
        # Keep old tokens restorable, while avoiding a stale false PERSON
        # classification when those restored role names are masked again.
        reverse = {
            value: key
            for key, value in self.mapping.items()
            if not ("_PERSON_" in key and common_role(value))
        }
        original_text = text
        for item in sorted(accepted, key=lambda x: x.start, reverse=True):
            value = text[item.start : item.end]
            token = reverse.get(value)
            if token is None:
                token = f"{self.prefix}_{item.entity_type}_{len(self.mapping) + 1}"
                self.mapping[token] = value
                reverse[value] = token
            text = text[: item.start] + token + text[item.end :]
        # A detector may recognize only one occurrence of the same personal name.
        # Replace all exact occurrences consistently, without scanning placeholders.
        if reverse:
            pattern = re.compile(
                "|".join(re.escape(v) for v in sorted(reverse, key=len, reverse=True))
            )
            text = pattern.sub(lambda match: reverse[match.group()], original_text)
        return text

    def restore(self, value, field=""):
        if isinstance(value, dict):
            return {key: self.restore(item, key) for key, item in value.items()}
        if isinstance(value, list):
            return [self.restore(item, field) for item in value]
        if isinstance(value, str) and self.mapping:
            # Numbered placeholders share prefixes: PERSON_1 is a prefix of
            # PERSON_10. Restore complete tokens in one pass so neither a
            # shorter placeholder nor text in a restored value is replaced.
            tokens = "|".join(
                re.escape(token)
                for token in sorted(self.mapping, key=len, reverse=True)
            )
            pattern = re.compile(
                r"(?<![A-Za-z0-9_])(?:" + tokens + r")(?![A-Za-z0-9_])"
            )
            value = pattern.sub(
                lambda match: escape(self.mapping[match.group()], quote=True)
                if field in {"bpmn", "xml"}
                else self.mapping[match.group()],
                value,
            )
        return value


def enforce_provider_policy(provider):
    from .provider import HFProvider

    if os.getenv("PRIVACY_MODE", "redacted_external") == "local_only" and isinstance(
        provider, (HFProvider)
    ):
        raise PrivacyError("EXTERNAL_PROVIDER_FORBIDDEN")
    if os.getenv("PRIVACY_MODE", "redacted_external") == "local_only":
        from urllib.parse import urlparse

        from .provider import OllamaProvider

        if isinstance(provider, OllamaProvider):
            host = urlparse(provider.base_url).hostname
            allowed = os.getenv(
                "LOCAL_MODEL_HOSTS", "localhost,127.0.0.1,ollama,host.docker.internal"
            ).split(",")
            if host not in allowed:
                raise PrivacyError("LOCAL_MODEL_HOST_FORBIDDEN")
