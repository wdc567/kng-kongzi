"""
Language detection utilities for automatic document language identification

This module provides language detection capabilities to automatically determine
the primary language of document content for knowledge graph entity extraction.
"""

import logging
from typing import Optional, List
from collections import Counter

logger = logging.getLogger(__name__)

# Common language codes and their display names
LANGUAGE_NAMES = {
    "en": "English",
    "zh": "Chinese",
    "zh-cn": "Chinese (Simplified)",
    "zh-tw": "Chinese (Traditional)",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "ru": "Russian",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "tr": "Turkish",
    "vi": "Vietnamese",
    "th": "Thai",
    "id": "Indonesian",
    "ar": "Arabic",
    "hi": "Hindi",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "mr": "Marathi",
    "gu": "Gujarati",
    "kn": "Kannada",
    "ml": "Malayalam",
    "pa": "Punjabi",
    "ur": "Urdu",
    "fa": "Persian",
    "he": "Hebrew",
    "el": "Greek",
    "cs": "Czech",
    "sk": "Slovak",
    "hu": "Hungarian",
    "ro": "Romanian",
    "bg": "Bulgarian",
    "hr": "Croatian",
    "sr": "Serbian",
    "sl": "Slovenian",
    "et": "Estonian",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "fi": "Finnish",
    "sv": "Swedish",
    "no": "Norwegian",
    "da": "Danish",
    "is": "Icelandic",
    "uk": "Ukrainian",
    "be": "Belarusian",
    "ka": "Georgian",
    "hy": "Armenian",
    "az": "Azerbaijani",
    "kk": "Kazakh",
    "ky": "Kyrgyz",
    "uz": "Uzbek",
    "tg": "Tajik",
    "mn": "Mongolian",
    "ms": "Malay",
    "tl": "Tagalog",
    "sw": "Swahili",
    "af": "Afrikaans",
}

# Default language if detection fails
DEFAULT_LANGUAGE = "English"


def detect_language_langdetect(text: str, min_length: int = 100) -> Optional[str]:
    """
    Detect language using langdetect library

    Args:
        text: Text content to analyze
        min_length: Minimum text length for reliable detection

    Returns:
        Language name in English (e.g., "English", "Chinese") or None if detection fails
    """
    try:
        from langdetect import detect, DetectorFactory, LangDetectException
        from langdetect.lang_detect_exception import LangDetectException

        # Set seed for reproducible results
        DetectorFactory.seed = 42

        # Clean and prepare text
        cleaned_text = text.strip()

        # Check if text is long enough for reliable detection
        if len(cleaned_text) < min_length:
            logger.debug(f"Text too short for reliable language detection ({len(cleaned_text)} chars)")
            return None

        # Detect language
        lang_code = detect(cleaned_text)
        logger.debug(f"Detected language code: {lang_code}")

        # Convert language code to language name
        lang_name = LANGUAGE_NAMES.get(lang_code.lower(), None)
        if lang_name:
            logger.info(f"Language detected: {lang_name} ({lang_code})")
            return lang_name
        else:
            logger.warning(f"Unknown language code: {lang_code}, defaulting to {DEFAULT_LANGUAGE}")
            return DEFAULT_LANGUAGE

    except ImportError:
        logger.warning("langdetect not installed. Install with: pip install langdetect")
        return None
    except LangDetectException as e:
        logger.warning(f"Language detection failed: {e}")
        return None
    except Exception as e:
        logger.warning(f"Unexpected error during language detection: {e}")
        return None


def detect_language_with_confidence(text: str, min_length: int = 100) -> tuple[Optional[str], float]:
    """
    Detect language with confidence score using langdetect

    Args:
        text: Text content to analyze
        min_length: Minimum text length for reliable detection

    Returns:
        Tuple of (language_name, confidence_score)
        confidence_score is between 0.0 and 1.0
    """
    try:
        from langdetect import detect_lang, DetectorFactory
        from langdetect.lang_detect_exception import LangDetectException

        DetectorFactory.seed = 42

        cleaned_text = text.strip()
        if len(cleaned_text) < min_length:
            return None, 0.0

        # Get language probabilities
        lang_probs = detect_lang(cleaned_text)

        if not lang_probs:
            return None, 0.0

        # Find language with highest probability
        best_lang = max(lang_probs.keys(), key=lambda x: lang_probs[x])
        confidence = lang_probs[best_lang]

        lang_name = LANGUAGE_NAMES.get(best_lang.lower(), DEFAULT_LANGUAGE)
        logger.info(f"Language detected: {lang_name} ({best_lang}) with confidence {confidence:.2f}")

        return lang_name, confidence

    except (ImportError, LangDetectException, Exception) as e:
        logger.warning(f"Language detection with confidence failed: {e}")
        return None, 0.0


def detect_language_simple(text: str) -> Optional[str]:
    """
    Simple rule-based language detection for quick identification

    Uses character ranges and common patterns to detect language.
    Less accurate but faster and doesn't require external libraries.

    Args:
        text: Text content to analyze

    Returns:
        Language name or None if cannot detect
    """
    if not text or len(text.strip()) < 10:
        return None

    # Count character types
    chinese_chars = 0
    japanese_chars = 0
    korean_chars = 0
    arabic_chars = 0
    cyrillic_chars = 0
    latin_chars = 0
    total_chars = 0

    for char in text:
        code = ord(char)
        total_chars += 1

        # Chinese characters (CJK Unified Ideographs)
        if 0x4E00 <= code <= 0x9FFF:
            chinese_chars += 1
        # Japanese Hiragana and Katakana
        elif 0x3040 <= code <= 0x309F or 0x30A0 <= code <= 0x30FF:
            japanese_chars += 1
        # Korean Hangul
        elif 0xAC00 <= code <= 0xD7A3 or 0x1100 <= code <= 0x11FF:
            korean_chars += 1
        # Arabic
        elif 0x0600 <= code <= 0x06FF:
            arabic_chars += 1
        # Cyrillic
        elif 0x0400 <= code <= 0x04FF:
            cyrillic_chars += 1
        # Latin letters
        elif (0x0041 <= code <= 0x005A) or (0x0061 <= code <= 0x007A):
            latin_chars += 1

    if total_chars == 0:
        return None

    # Calculate percentages
    chinese_pct = chinese_chars / total_chars
    japanese_pct = japanese_chars / total_chars
    korean_pct = korean_chars / total_chars
    arabic_pct = arabic_chars / total_chars
    cyrillic_pct = cyrillic_chars / total_chars
    latin_pct = latin_chars / total_chars

    # Determine dominant script with threshold
    threshold = 0.1  # At least 10% of characters should be from the script

    if chinese_pct > threshold:
        return "Chinese"
    elif japanese_pct > threshold:
        return "Japanese"
    elif korean_pct > threshold:
        return "Korean"
    elif arabic_pct > threshold:
        return "Arabic"
    elif cyrillic_pct > threshold:
        return "Russian"
    elif latin_pct > 0.5:
        # For Latin script, we can't determine specific language without more analysis
        # Default to English for Western European languages
        return "English"

    return None


def detect_language(text: str, method: str = "auto", min_length: int = 100) -> str:
    """
    Main language detection function with multiple methods

    Args:
        text: Text content to analyze
        method: Detection method - "auto", "langdetect", or "simple"
        min_length: Minimum text length for langdetect method

    Returns:
        Detected language name or DEFAULT_LANGUAGE if detection fails
    """
    if not text or len(text.strip()) < 10:
        logger.debug("Text too short for language detection")
        return DEFAULT_LANGUAGE

    if method == "auto":
        # Try simple detection first (fast, no dependencies)
        simple_result = detect_language_simple(text)
        if simple_result:
            return simple_result

        # Fall back to langdetect for more accurate results
        langdetect_result = detect_language_langdetect(text, min_length)
        if langdetect_result:
            return langdetect_result

        logger.warning("All language detection methods failed, using default")
        return DEFAULT_LANGUAGE

    elif method == "langdetect":
        result = detect_language_langdetect(text, min_length)
        return result if result else DEFAULT_LANGUAGE

    elif method == "simple":
        result = detect_language_simple(text)
        return result if result else DEFAULT_LANGUAGE

    else:
        logger.warning(f"Unknown detection method: {method}, using auto")
        return detect_language(text, "auto", min_length)


def detect_language_from_chunks(chunks: List[str], method: str = "auto") -> str:
    """
    Detect language from multiple text chunks

    Combines multiple chunks for more accurate language detection.

    Args:
        chunks: List of text chunks
        method: Detection method

    Returns:
        Detected language name or DEFAULT_LANGUAGE
    """
    if not chunks:
        return DEFAULT_LANGUAGE

    # Combine chunks for better detection accuracy
    # Take first few chunks to avoid processing too much text
    max_chunks = 5
    combined_text = " ".join(chunk.strip() for chunk in chunks[:max_chunks] if chunk.strip())

    return detect_language(combined_text, method)


# Utility function for getting language code from name
def get_language_code(language_name: str) -> Optional[str]:
    """
    Get language code from language name

    Args:
        language_name: Language name (e.g., "English", "Chinese")

    Returns:
        Language code (e.g., "en", "zh") or None if not found
    """
    for code, name in LANGUAGE_NAMES.items():
        if name.lower() == language_name.lower():
            return code
    return None
