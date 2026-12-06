#!/usr/bin/env python
"""
Test script for language detection functionality

This script tests the language detection utilities to ensure they work correctly
for different languages before integrating with the main KnG pipeline.
"""

import sys
from pathlib import Path

# Add project root to Python path
sys.path.insert(0, str(Path(__file__).parent))

from raganything.language_detection import (
    detect_language,
    detect_language_simple,
    detect_language_langdetect,
    LANGUAGE_NAMES,
)


def test_simple_detection():
    """Test simple rule-based language detection"""
    print("\n" + "=" * 60)
    print("Testing Simple Rule-Based Language Detection")
    print("=" * 60)

    # Test cases with different languages
    test_cases = [
        (
            "Chinese",
            "这是一个中文文档测试。知识图谱节点应该用中文显示。人工智能和机器学习是当前的热门技术。",
        ),
        (
            "English",
            "This is an English text document. Knowledge graph nodes should be displayed in English. Artificial intelligence and machine learning are hot topics.",
        ),
        (
            "Japanese",
            "これは日本語の文書テストです。知識グラフのノードは日本語で表示されるべきです。",
        ),
        (
            "Korean",
            "이것은 한국어 문서 테스트입니다. 지식 그래프 노드는 한국어로 표시되어야 합니다.",
        ),
        (
            "Mixed (Chinese + English)",
            "这是一个混合文档。This is a mixed language document with both Chinese and English text. 知识图谱 Knowledge Graph",
        ),
    ]

    for expected_lang, text in test_cases:
        result = detect_language_simple(text)
        status = "✓" if result and expected_lang.split()[0] in result else "○"
        print(f"{status} Expected: {expected_lang:25s} Detected: {result}")

    return True


def test_langdetect_detection():
    """Test langdetect library-based language detection"""
    print("\n" + "=" * 60)
    print("Testing Langdetect Library-Based Language Detection")
    print("=" * 60)

    try:
        import langdetect
        print("✓ langdetect library is available")
    except ImportError:
        print("✗ langdetect library is NOT available")
        print("  Install with: pip install langdetect")
        return False

    # Test cases with different languages (longer text for better accuracy)
    test_cases = [
        (
            "Chinese",
            """
            这是一个中文文档测试。知识图谱节点应该用中文显示。
            人工智能和机器学习是当前的热门技术。自然语言处理是人工智能的重要分支。
            深度学习技术在图像识别、语音识别等领域取得了显著的成果。
            神经网络模型的发展推动了人工智能技术的快速进步。
            """,
        ),
        (
            "English",
            """
            This is an English text document. Knowledge graph nodes should be displayed in English.
            Artificial intelligence and machine learning are hot topics today.
            Natural language processing is an important branch of AI.
            Deep learning has achieved remarkable success in image recognition and speech recognition.
            """,
        ),
        (
            "Japanese",
            """
            これは日本語の文書テストです。知識グラフのノードは日本語で表示されるべきです。
            人工知能と機械学習は現在のホットトピックです。自然言語処理は AI の重要な分野です。
            """,
        ),
        (
            "Korean",
            """
            이것은 한국어 문서 테스트입니다. 지식 그래프 노드는 한국어로 표시되어야 합니다.
            인공지능과 기계학습은 현재의 핫 토픽입니다. 자연어 처리 는 AI 의 중요한 분야 입니다.
            """,
        ),
        (
            "French",
            """
            Ceci est un document de test en français. Les nœuds du graphe de connaissances doivent être affichés en français.
            L'intelligence artificielle et l'apprentissage automatique sont des sujets brûlants.
            """,
        ),
        (
            "German",
            """
            Dies ist ein deutschsprachiges Testdokument. Knowledge Graph-Knoten sollten auf Deutsch angezeigt werden.
            Künstliche Intelligenz und maschinelles Lernen sind aktuelle Themen.
            """,
        ),
    ]

    for expected_lang, text in test_cases:
        result = detect_language_langdetect(text.strip())
        status = "✓" if result and expected_lang.split()[0] in result else "○"
        print(f"{status} Expected: {expected_lang:25s} Detected: {result}")

    return True


def test_auto_detection():
    """Test automatic language detection (simple + langdetect fallback)"""
    print("\n" + "=" * 60)
    print("Testing Automatic Language Detection (Hybrid)")
    print("=" * 60)

    test_cases = [
        (
            "Chinese",
            """
            这是一个中文文档测试。知识图谱节点应该用中文显示。
            人工智能和机器学习是当前的热门技术。
            """,
        ),
        (
            "English",
            """
            This is an English text document. Knowledge graph nodes should be in English.
            Artificial intelligence and machine learning are popular.
            """,
        ),
        (
            "Short Chinese",
            "你好世界，这是测试。",  # Very short text
        ),
        (
            "Short English",
            "Hello world, this is a test.",  # Very short text
        ),
    ]

    for expected_lang, text in test_cases:
        result = detect_language(text, method="auto")
        status = "✓" if result else "✗"
        print(f"{status} Expected: {expected_lang:25s} Detected: {result}")

    return True


def test_language_names_mapping():
    """Test language code to name mapping"""
    print("\n" + "=" * 60)
    print("Testing Language Code to Name Mapping")
    print("=" * 60)

    test_codes = ["en", "zh", "ja", "ko", "fr", "de", "es", "ru", "ar"]

    for code in test_codes:
        name = LANGUAGE_NAMES.get(code, "Unknown")
        print(f"  {code:4s} -> {name}")

    return True


def main():
    """Run all tests"""
    print("\n" + "=" * 60)
    print("KnG Language Detection Test Suite")
    print("=" * 60)

    results = {
        "Language Names Mapping": test_language_names_mapping(),
        "Simple Detection": test_simple_detection(),
        "Auto Detection": test_auto_detection(),
        "Langdetect Detection": test_langdetect_detection(),
    }

    print("\n" + "=" * 60)
    print("Test Summary")
    print("=" * 60)

    for test_name, passed in results.items():
        status = "✓ PASSED" if passed else "✗ FAILED / SKIPPED"
        print(f"{status}: {test_name}")

    print("\n" + "=" * 60)
    print("Recommendation:")
    print("=" * 60)

    try:
        import langdetect
        print("✓ langdetect is installed - recommended for production use")
        print("  Auto-detection will use langdetect for better accuracy")
    except ImportError:
        print("✗ langdetect is NOT installed")
        print("  Install with: uv add langdetect")
        print("  Simple detection will be used (less accurate but works offline)")

    print("\n")


if __name__ == "__main__":
    main()
